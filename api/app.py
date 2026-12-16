from concurrent.futures import ThreadPoolExecutor
from functools import partial
import hmac
import threading
import time
from typing import Callable, Dict, List

from flask import Flask, abort, jsonify, request

from config import Config
from monitors.external import get_exported_events
from monitors.prometheus import get_prometheus_events

app = Flask(__name__)

# Order clusters so that prod comes on top and dev on bottom (reverse=True).
CLUSTER_ORDER = {"d": 0, "t": 1, "r": 2, "p": 3}

_cache_lock = threading.Lock()
_cache_entry = (0.0, [])


def clear_events_cache() -> None:
    global _cache_entry
    with _cache_lock:
        _cache_entry = (0.0, [])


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

    max_workers = min(len(tasks), Config.max_workers)
    events: List[Dict] = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(task) for task in tasks]
        for future in futures:
            events.extend(future.result())

    return events


def get_raw_events() -> List[Dict]:
    global _cache_entry
    ttl = Config.events_cache_ttl
    if ttl <= 0:
        return _fetch_raw_events()

    expires_at, cached = _cache_entry
    if time.monotonic() < expires_at:
        return cached

    with _cache_lock:
        expires_at, cached = _cache_entry
        if time.monotonic() < expires_at:
            return cached
        events = _fetch_raw_events()
        _cache_entry = (time.monotonic() + ttl, events)
        return events


def _event_sort_key(event: Dict):
    cluster = event.get("cluster") or ""
    rank = CLUSTER_ORDER.get(cluster[0], -1) if cluster else -1
    return (rank, event.get("triggered", 0))


def _format_triggered(triggered) -> str:
    if triggered == 0:
        return "Never seen as 'OK'"
    return time.strftime("%a, %d %H:%M", time.localtime(triggered))


# Unprotected endpoint
@app.route('/api/events', methods=['GET'])
def events():
    raw_events = get_raw_events()
    sorted_events = sorted(raw_events, key=_event_sort_key, reverse=True)
    formatted_events = [
        {**event, "triggered": _format_triggered(event.get("triggered", 0))}
        for event in sorted_events
    ]

    response = jsonify(formatted_events)
    response.headers["Cache-Control"] = "no-cache"
    response.add_etag()
    return response.make_conditional(request)


# Protected endpoint
@app.route('/api/exports', methods=['GET'])
def exports():
    auth_header_value = request.headers.get("AUTHORIZATION") or ""
    parts = auth_header_value.split(" ")
    key = parts[1] if len(parts) > 1 else ""
    if not key and auth_header_value:
        print("Failed to get key from export request.")

    if Config.export_secret and hmac.compare_digest(key, Config.export_secret):
        raw_events = get_raw_events()
        exported_events = [
            {**event, "source": Config.deployment_name}
            for event in raw_events
        ]
        return jsonify(exported_events)

    return abort(403)


if __name__ == '__main__':
    app.run(host="0.0.0.0", port=5000, debug=Config.flask_debug)
