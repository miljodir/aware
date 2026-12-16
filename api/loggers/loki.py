import re
from typing import List

from config import Config
from utils import get_request_timeout, http_session

regex = re.compile(r'\x1B\[[0-?]*[ -/]*[@-~]')


def strip_ansi_escape(text: str) -> str:
    if '\x1b' not in text:
        return text
    return regex.sub('', text)


def get_container_logs(instance: str, cluster: str) -> List[str]:
    cluster_matcher = f'cluster="{cluster}"' if cluster else 'cluster=~""'
    parameters = {
        "query": f'{{{cluster_matcher},pod="{instance}"}}',
        "limit": 20,
        "direction": "backward"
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
        return [
            strip_ansi_escape(line[1])
            for line in result[0].get("values", [])
        ]
    return [f"No logs for instance {instance} within the time frame..."]
