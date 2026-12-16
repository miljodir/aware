import atexit
from concurrent.futures import ThreadPoolExecutor
import threading
from typing import Dict, List, Optional, Tuple

from config import Config
from loggers.loki import get_container_logs
from utils import (dead_mans_switch, get_request_timeout, http_session,
                   local_to_epoch_time, truncate_string)

_DEFAULT_LOGS = ["No logs..."]

_loki_executor_lock = threading.Lock()
_loki_executor: Optional[ThreadPoolExecutor] = None


def _get_loki_executor() -> ThreadPoolExecutor:
    global _loki_executor
    executor = _loki_executor
    if executor is not None:
        return executor
    with _loki_executor_lock:
        if _loki_executor is None:
            _loki_executor = ThreadPoolExecutor(
                max_workers=Config.max_workers,
                thread_name_prefix="loki-fetch",
            )
            atexit.register(_loki_executor.shutdown, wait=False)
        return _loki_executor


def _fetch_loki_logs_batch(targets: List[Tuple[str, str]]) -> Dict[Tuple[str, str], List[str]]:
    if not targets:
        return {}
    if len(targets) == 1:
        pod, cluster = targets[0]
        return {(pod, cluster): get_container_logs(pod, cluster)}

    executor = _get_loki_executor()
    futures = [
        (target, executor.submit(get_container_logs, target[0], target[1]))
        for target in targets
    ]
    return {target: future.result() for target, future in futures}


def get_prometheus_events() -> List[Dict]:
    try:
        response = http_session.get(
            url=Config.prometheus_api,
            timeout=get_request_timeout(Config.request_timeout),
        )
        response.raise_for_status()
        data = response.json()
    except Exception as e:
        print(f'Fatal: Could not GET prometheus API {Config.prometheus_api}. Error: {e}')
        return dead_mans_switch("Prometheus events", Config.prometheus_api, e)

    ignored = Config.ignore_alert_list
    if not isinstance(ignored, (set, frozenset)):
        ignored = frozenset(ignored)

    filtered = [
        alert for alert in data['data']['alerts']
        if alert.get('labels', {}).get('alertname') not in ignored
    ]

    loki_enabled = bool(Config.loki_api)
    unique_loki_targets: List[Tuple[str, str]] = []
    if loki_enabled:
        seen = set()
        for alert in filtered:
            labels = alert.get("labels") or {}
            pod = labels.get("pod")
            if pod:
                target = (pod, labels.get("cluster") or "")
                if target not in seen:
                    seen.add(target)
                    unique_loki_targets.append(target)

    logs_by_target = _fetch_loki_logs_batch(unique_loki_targets)

    events = []
    for alert in filtered:
        labels = alert.get("labels") or {}
        annotations = alert.get("annotations") or {}
        message = (
            annotations["description"]
            if "description" in annotations
            else annotations.get("summary")
        )
        cluster = labels.get("cluster")
        if cluster is None:
            cluster = ""

        pod = labels.get("pod")
        logs = (
            list(logs_by_target[(pod, cluster)])
            if loki_enabled and pod
            else list(_DEFAULT_LOGS)
        )
        events.append({
            'alertname': labels.get('alertname'),
            'namespace': labels.get('namespace'),
            'severity': labels.get('severity'),
            'message': truncate_string(message),
            'triggered': local_to_epoch_time(alert['activeAt']),
            "cluster": cluster,
            "logs": logs,
        })

    return events
