import threading
from typing import Dict, List, Tuple

from config import Config
from utils import dead_mans_switch, get_request_timeout, http_session

_etag_lock = threading.Lock()
_etag_cache: Dict[str, Tuple[str, List[Dict]]] = {}


def clear_external_cache() -> None:
    with _etag_lock:
        _etag_cache.clear()


def get_exported_events(url: str) -> List[Dict]:
    headers = {"AUTHORIZATION": f"Key {Config.export_secret}"}
    with _etag_lock:
        cached = _etag_cache.get(url)
    if cached is not None:
        headers["If-None-Match"] = cached[0]

    try:
        response = http_session.get(
            url=url,
            headers=headers,
            timeout=get_request_timeout(Config.request_timeout),
        )
        if response.status_code == 304 and cached is not None:
            return cached[1]
        if response.status_code == 404:
            msg = "ERROR: External url returned 404 status"
            print(msg)
            return dead_mans_switch("Imports", url, msg)
        response.raise_for_status()
        data = response.json()
        etag = response.headers.get("ETag")
        if etag:
            with _etag_lock:
                _etag_cache[url] = (etag, data)
        return data
    except Exception as e:
        print(f"Fatal: Could not GET the from the external url {url}. Error: {e}")
        return dead_mans_switch("Imports", url, e)
