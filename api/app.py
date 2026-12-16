import atexit
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
import gzip
import hashlib
import hmac
import json
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from flask import Flask, Response, abort, request

from config import Config
from loggers.loki import clear_logs_cache, get_container_logs
from monitors.external import clear_external_cache, get_exported_events
from monitors.prometheus import get_prometheus_events

app = Flask(__name__)

# Order clusters so that prod comes on top and dev on bottom (reverse=True).
CLUSTER_ORDER = {"d": 0, "t": 1, "r": 2, "p": 3}
GZIP_MIN_BYTES = 512
_LABEL_VALUE_RE = re.compile(r"^[a-zA-Z0-9._:/-]{1,253}$")
_CLUSTER_VALUE_RE = re.compile(r"^[a-zA-Z0-9._:/-]{0,253}$")


class _EncodedPayload:
    __slots__ = ("body", "etag", "_gzip_body", "_gzip_lock")

    def __init__(self, data: Any) -> None:
        self.body = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.etag = hashlib.blake2b(self.body, digest_size=16).hexdigest()
        self._gzip_body: Optional[bytes] = None
        self._gzip_lock = threading.Lock()

    def get_gzip_body(self) -> bytes:
        cached = self._gzip_body
        if cached is not None:
            return cached
        with self._gzip_lock:
            if self._gzip_body is None:
                self._gzip_body = gzip.compress(self.body, compresslevel=6)
            return self._gzip_body


@dataclass(frozen=True)
class _EventsSnapshot:
    events_payload: _EncodedPayload
    exports_payload: _EncodedPayload
    fresh_until: float
    stale_until: float


_executor_lock = threading.Lock()
_source_executor: Optional[ThreadPoolExecutor] = None
_refresh_executor: Optional[ThreadPoolExecutor] = None

_cache_lock = threading.Lock()
_snapshot: Optional[_EventsSnapshot] = None
_refresh_in_progress = False
_cache_generation = 0


def _get_source_executor() -> ThreadPoolExecutor:
    global _source_executor
    executor = _source_executor
    if executor is not None:
        return executor
    with _executor_lock:
        if _source_executor is None:
            _source_executor = ThreadPoolExecutor(
                max_workers=Config.max_workers,
                thread_name_prefix="source-fetch",
            )
            atexit.register(_source_executor.shutdown, wait=False)
        return _source_executor


def _get_refresh_executor() -> ThreadPoolExecutor:
    global _refresh_executor
    executor = _refresh_executor
    if executor is not None:
        return executor
    with _executor_lock:
        if _refresh_executor is None:
            _refresh_executor = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="cache-refresh",
            )
            atexit.register(_refresh_executor.shutdown, wait=False)
        return _refresh_executor


def clear_events_cache() -> None:
    global _snapshot, _cache_generation
    with _cache_lock:
        _cache_generation += 1
        _snapshot = None
    clear_external_cache()
    clear_logs_cache()


def _fetch_raw_events() -> List[Dict]:
    tasks: List[Callable[[], List[Dict]]] = []

    if Config.prometheus_api:
        tasks.append(get_prometheus_events)

    for external_url in Config.import_urls_list:
        tasks.append(partial(get_exported_events, external_url))

    if not tasks:
        return []
    if len(tasks) == 1:
        return tasks[0]()

    executor = _get_source_executor()
    futures = [executor.submit(task) for task in tasks]
    events: List[Dict] = []
    for future in futures:
        events.extend(future.result())

    return events


def _event_sort_key(event: Dict):
    cluster = event.get("cluster") or ""
    rank = CLUSTER_ORDER.get(cluster[0], -1) if cluster else -1
    return (rank, event.get("triggered", 0))


def _format_triggered(triggered) -> str:
    if triggered == 0:
        return "Never seen as 'OK'"
    return time.strftime("%a, %d %H:%M", time.localtime(triggered))


def _build_snapshot(raw_events: List[Dict]) -> _EventsSnapshot:
    sorted_events = sorted(raw_events, key=_event_sort_key, reverse=True)
    formatted_events = [
        {**event, "triggered": _format_triggered(event.get("triggered", 0))}
        for event in sorted_events
    ]
    exported_events = [
        {**event, "source": Config.deployment_name}
        for event in raw_events
    ]

    ttl = Config.events_cache_ttl
    now = time.monotonic()
    fresh_until = now + ttl
    stale_until = now + max(ttl, Config.events_stale_ttl) if ttl > 0 else 0.0
    return _EventsSnapshot(
        events_payload=_EncodedPayload(formatted_events),
        exports_payload=_EncodedPayload(exported_events),
        fresh_until=fresh_until,
        stale_until=stale_until,
    )


def _background_refresh(expected_generation: int) -> None:
    global _snapshot, _refresh_in_progress
    try:
        new_snapshot = _build_snapshot(_fetch_raw_events())
        with _cache_lock:
            if _cache_generation == expected_generation:
                _snapshot = new_snapshot
    except Exception as e:
        print(f"Background events refresh failed: {e}")
    finally:
        with _cache_lock:
            _refresh_in_progress = False


def _get_snapshot() -> _EventsSnapshot:
    global _snapshot, _refresh_in_progress
    ttl = Config.events_cache_ttl
    if ttl <= 0:
        return _build_snapshot(_fetch_raw_events())

    now = time.monotonic()
    snap = _snapshot
    if snap is not None:
        if now < snap.fresh_until:
            return snap
        if now < snap.stale_until:
            if not _refresh_in_progress:
                with _cache_lock:
                    if not _refresh_in_progress:
                        _refresh_in_progress = True
                        _get_refresh_executor().submit(_background_refresh, _cache_generation)
            return snap

    with _cache_lock:
        now = time.monotonic()
        snap = _snapshot
        if snap is not None and now < snap.stale_until:
            return snap
        generation = _cache_generation
        new_snapshot = _build_snapshot(_fetch_raw_events())
        if _cache_generation == generation:
            _snapshot = new_snapshot
        return new_snapshot


def get_raw_events() -> List[Dict]:
    return _fetch_raw_events()


def _client_accepts_gzip() -> bool:
    accept_encoding = request.headers.get("Accept-Encoding", "")
    return "gzip" in accept_encoding.lower()


def _make_json_response(payload: _EncodedPayload) -> Response:
    use_gzip = len(payload.body) >= GZIP_MIN_BYTES and _client_accepts_gzip()
    etag = f"{payload.etag}-gzip" if use_gzip else payload.etag

    if request.if_none_match.contains(etag):
        response = Response(status=304)
        response.set_etag(etag)
        response.headers["Cache-Control"] = "no-cache"
        response.headers["Vary"] = "Accept-Encoding"
        return response

    body = payload.get_gzip_body() if use_gzip else payload.body
    response = Response(body, status=200, mimetype="application/json")
    response.set_etag(etag)
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Vary"] = "Accept-Encoding"
    if use_gzip:
        response.headers["Content-Encoding"] = "gzip"
    return response


# Unprotected endpoint
@app.route('/api/events', methods=['GET'])
def events():
    return _make_json_response(_get_snapshot().events_payload)


@app.route('/api/logs', methods=['GET'])
def logs():
    pod = (request.args.get("pod") or "").strip()
    cluster = (request.args.get("cluster") or "").strip()
    if not _LABEL_VALUE_RE.match(pod) or not _CLUSTER_VALUE_RE.match(cluster):
        return abort(400)

    if not Config.loki_api:
        return _make_json_response(_EncodedPayload(["No logs..."]))

    return _make_json_response(_EncodedPayload(get_container_logs(pod, cluster)))


# Protected endpoint
@app.route('/api/exports', methods=['GET'])
def exports():
    auth_header_value = request.headers.get("AUTHORIZATION") or ""
    parts = auth_header_value.split(" ")
    key = parts[1] if len(parts) > 1 else ""
    if not key and auth_header_value:
        print("Failed to get key from export request.")

    if Config.export_secret and hmac.compare_digest(key, Config.export_secret):
        return _make_json_response(_get_snapshot().exports_payload)

    return abort(403)


if __name__ == '__main__':
    app.run(host="0.0.0.0", port=5000, debug=Config.flask_debug)
