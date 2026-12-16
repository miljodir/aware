from typing import Dict, List

from config import Config
from utils import (dead_mans_switch, get_request_timeout, http_session,
                   local_to_epoch_time, truncate_string)

_DEFAULT_LOGS = ["No logs..."]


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

    loki_enabled = bool(Config.loki_api)
    events = []
    for alert in data['data']['alerts']:
        labels = alert.get("labels") or {}
        if labels.get('alertname') in ignored:
            continue

        annotations = alert.get("annotations") or {}
        message = (
            annotations["description"]
            if "description" in annotations
            else annotations.get("summary")
        )
        cluster = labels.get("cluster")
        if cluster is None:
            cluster = ""

        event = {
            'alertname': labels.get('alertname'),
            'namespace': labels.get('namespace'),
            'severity': labels.get('severity'),
            'message': truncate_string(message),
            'triggered': local_to_epoch_time(alert['activeAt']),
            "cluster": cluster,
        }
        pod = labels.get("pod")
        if loki_enabled and pod:
            event["pod"] = pod
        else:
            event["logs"] = list(_DEFAULT_LOGS)

        events.append(event)

    return events
