from typing import Dict, List

from config import Config
from utils import dead_mans_switch, http_session


def get_exported_events(url) -> List[Dict]:
    headers = {"AUTHORIZATION": f"Key {Config.export_secret}"}
    try:
        response = http_session.get(
            url=url,
            headers=headers,
            timeout=Config.request_timeout,
        )
        if response.status_code == 404:
            msg = "ERROR: External url returned 404 status"
            print(msg)
            return dead_mans_switch("Imports", url, msg)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"Fatal: Could not GET the from the external url {url}. Error: {e}")
        return dead_mans_switch("Imports", url, e)
