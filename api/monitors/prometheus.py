from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Tuple

from config import Config
from loggers.loki import get_container_logs
from utils import (dead_mans_switch, http_session, local_to_epoch_time,
                   truncate_string)

_DEFAULT_LOGS = ["No logs..."]


def _fetch_loki_logs_batch(targets: List[Tuple[str, str]]) -> Dict[Tuple[str, str], List[str]]:
    if not targets:
        return {}
    if len(targets) == 1:
        pod, cluster = targets[0]
        return {(pod, cluster): get_container_logs(pod, cluster)}

    max_workers = min(len(targets), Config.max_workers)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [
            (target, executor.submit(get_container_logs, target[0], target[1]))
            for target in targets
        ]
        return {target: future.result() for target, future in futures}


def get_prometheus_events() -> List[Dict]:
    try:
        response = http_session.get(
            url=Config.prometheus_api,
            timeout=Config.request_timeout,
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
