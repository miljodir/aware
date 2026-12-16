from datetime import datetime
from http.cookiejar import DefaultCookiePolicy
import time
from typing import Dict, List, Tuple

import requests
from requests.adapters import HTTPAdapter

_EPOCH = datetime(1970, 1, 1)


def create_http_session(pool_connections: int = 16, pool_maxsize: int = 32) -> requests.Session:
    session = requests.Session()
    session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
    adapter = HTTPAdapter(pool_connections=pool_connections, pool_maxsize=pool_maxsize)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


http_session = create_http_session()


def get_request_timeout(read_timeout: float) -> Tuple[float, float]:
    return (min(2.0, read_timeout), read_timeout)


def get_path(event, first_key, *keys):
    value = event.get(first_key, {})
    if keys is None:
        return value
    for key in keys:
        if isinstance(value, dict) and key in value:
            value = value.get(key, {})
        else:
            return None
    return value


def dead_mans_switch(name, url, error) -> List[Dict]:
    message = f"Failed to fetch data from {url}. {error}"
    return [{
        'alertname': f"Fetch {name} failed",
        'namespace': "Aware",
        'severity': "critical",
        'message': message,
        'triggered': time.time(),
        "cluster": "contoso",
        "logs": [message],
    }]


def local_to_epoch_time(local_string: str) -> int:
    normalized = local_string.split(".", 1)[0].rstrip("Z")
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is not None:
        return int(dt.timestamp())
    return int((dt - _EPOCH).total_seconds())


def truncate_string(string, length=140) -> str:
    if not string:
        return ""
    return (string[:length] + '...') if len(string) > length else string
