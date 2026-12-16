import os
from typing import Optional


def _parse_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _parse_float(value: Optional[str], default: float) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _parse_int(value: Optional[str], default: int, minimum: int = 1) -> int:
    if value is None:
        return default
    try:
        return max(minimum, int(value))
    except ValueError:
        return default


class Config:
    export_secret = os.getenv("EXPORT_SECRET")
    deployment_name = os.getenv("DEPLOYMENT_NAME", "none")
    _ignore_alert_list_ = os.getenv('IGNORE_PROMETHEUS_ALERTS')
    ignore_alert_list = (
        frozenset(alert.strip() for alert in _ignore_alert_list_.split(',') if alert.strip())
        if _ignore_alert_list_
        else frozenset()
    )
    _import_urls_list_ = os.getenv("IMPORT_URLS")
    import_urls_list = (
        [url.strip() for url in _import_urls_list_.split(";") if url.strip()]
        if _import_urls_list_
        else []
    )
    flask_debug = _parse_bool(os.getenv('FLASK_DEBUG'), default=False)
    prometheus_api = os.getenv('PROMETHEUS_API')
    loki_api = os.getenv("LOKI_API")
    loki_passwd = os.getenv("LOKI_PASSWD")
    loki_lookback_minutes = _parse_int(os.getenv("LOKI_LOOKBACK_MINUTES"), default=60, minimum=1)
    loki_cache_ttl = _parse_float(os.getenv("LOKI_CACHE_TTL"), default=15.0)
    request_timeout = _parse_float(os.getenv("REQUEST_TIMEOUT"), default=5.0)
    events_cache_ttl = _parse_float(os.getenv("EVENTS_CACHE_TTL"), default=10.0)
    events_stale_ttl = _parse_float(os.getenv("EVENTS_STALE_TTL"), default=20.0)
    max_workers = _parse_int(os.getenv("MAX_WORKERS"), default=10, minimum=1)
