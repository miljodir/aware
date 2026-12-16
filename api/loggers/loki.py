from collections import OrderedDict
import re
import threading
import time
from typing import List, Tuple

from config import Config
from utils import get_request_timeout, http_session

regex = re.compile(r'\x1B\[[0-?]*[ -/]*[@-~]')
_LOGS_CACHE_MAX_ENTRIES = 256
_logs_cache_lock = threading.Lock()
_logs_cache: "OrderedDict[Tuple[str, str], Tuple[float, List[str]]]" = OrderedDict()


def clear_logs_cache() -> None:
    with _logs_cache_lock:
        _logs_cache.clear()


def strip_ansi_escape(text: str) -> str:
    if '\x1b' not in text:
        return text
    return regex.sub('', text)


def _escape_logql_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def get_container_logs(instance: str, cluster: str) -> List[str]:
    ttl = Config.loki_cache_ttl
    cache_key = (instance, cluster)
    now = time.monotonic()

    if ttl > 0:
        with _logs_cache_lock:
            cached = _logs_cache.get(cache_key)
            if cached is not None:
                expires_at, cached_lines = cached
                if now < expires_at:
                    _logs_cache.move_to_end(cache_key)
                    return list(cached_lines)
                del _logs_cache[cache_key]

    safe_instance = _escape_logql_value(instance)
    cluster_matcher = f'cluster="{_escape_logql_value(cluster)}"' if cluster else 'cluster=~""'
    end_ns = time.time_ns()
    start_ns = end_ns - int(Config.loki_lookback_minutes * 60 * 1_000_000_000)
    parameters = {
        "query": f'{{{cluster_matcher},pod="{safe_instance}"}}',
        "limit": 20,
        "direction": "backward",
        "start": str(start_ns),
        "end": str(end_ns),
    }
    try:
        response = http_session.get(
            url=Config.loki_api,
            params=parameters,
            timeout=get_request_timeout(Config.request_timeout),
        )
        response.raise_for_status()
        data = response.json()
    except Exception as e:
        print(f'Fatal: Could not GET loki API {Config.loki_api}. Error: {e}')
        return ["ERROR: Failed to fetch logs..."]

    result = data.get("data", {}).get("result")
    if result:
        lines = [
            strip_ansi_escape(line[1])
            for line in result[0].get("values", [])
        ]
    else:
        lines = [f"No logs for instance {instance} within the time frame..."]

    if ttl > 0:
        with _logs_cache_lock:
            _logs_cache[cache_key] = (time.monotonic() + ttl, lines)
            _logs_cache.move_to_end(cache_key)
            while len(_logs_cache) > _LOGS_CACHE_MAX_ENTRIES:
                _logs_cache.popitem(last=False)

    return list(lines)
