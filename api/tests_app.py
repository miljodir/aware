import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from app import app, clear_events_cache
from monitors.prometheus import get_prometheus_events
from utils import local_to_epoch_time


def _mock_json_response(payload, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


class TestApp(unittest.TestCase):
    def setUp(self):
        clear_events_cache()
        self.client = app.test_client()

    def tearDown(self):
        clear_events_cache()

    def test_local_to_epoch_time(self):
        self.assertEqual(local_to_epoch_time("2020-11-14T10:28:59Z"), 1605349739)
        self.assertEqual(local_to_epoch_time("2020-11-14T10:28:59.987654Z"), 1605349739)
        self.assertEqual(local_to_epoch_time("2020-11-14T10:28:59+00:00"), 1605349739)

    @patch("app.Config")
    @patch("monitors.prometheus.http_session.get")
    def test_events_sorting_and_conditional_etag(self, prometheus_get, mock_config):
        mock_config.prometheus_api = "http://prom.test/alerts"
        mock_config.import_urls_list = []
        mock_config.events_cache_ttl = 10.0
        mock_config.max_workers = 4

        prometheus_get.return_value = _mock_json_response({
            "status": "success",
            "data": {
                "alerts": [
                    {
                        "labels": {
                            "alertname": "DevAlert",
                            "namespace": "ns-d",
                            "severity": "warning",
                            "cluster": "d-aks",
                        },
                        "annotations": {"summary": "dev issue"},
                        "activeAt": "2020-11-14T10:28:59Z",
                    },
                    {
                        "labels": {
                            "alertname": "UnknownClusterAlert",
                            "namespace": "ns-u",
                            "severity": "warning",
                            "cluster": "contoso",
                        },
                        "annotations": {"summary": "unknown cluster issue"},
                        "activeAt": "2020-11-14T10:28:59Z",
                    },
                    {
                        "labels": {
                            "alertname": "ProdAlert",
                            "namespace": "ns-p",
                            "severity": "critical",
                            "cluster": "p-aks",
                        },
                        "annotations": {"description": "prod issue"},
                        "activeAt": "2020-11-14T10:28:59Z",
                    },
                ]
            },
        })

        with patch("monitors.prometheus.Config") as prom_cfg:
            prom_cfg.prometheus_api = "http://prom.test/alerts"
            prom_cfg.ignore_alert_list = frozenset()
            prom_cfg.loki_api = None
            prom_cfg.request_timeout = 5.0
            prom_cfg.max_workers = 4

            res1 = self.client.get("/api/events")
            self.assertEqual(res1.status_code, 200)
            self.assertEqual(res1.headers.get("Cache-Control"), "no-cache")
            etag = res1.headers.get("ETag")
            self.assertIsNotNone(etag)

            data = res1.get_json()
            # Prod first, then dev, then unknown cluster sorted safely without crashing
            self.assertEqual(
                [e["alertname"] for e in data],
                ["ProdAlert", "DevAlert", "UnknownClusterAlert"],
            )

            # Conditional request with matching ETag returns 304 and hits cache (no extra upstream calls)
            res2 = self.client.get("/api/events", headers={"If-None-Match": etag})
            self.assertEqual(res2.status_code, 304)
            self.assertEqual(prometheus_get.call_count, 1)

    @patch("app.Config")
    @patch("app.get_exported_events")
    def test_concurrent_source_fetching(self, mock_export, mock_config):
        mock_config.prometheus_api = None
        mock_config.import_urls_list = ["http://a.test", "http://b.test", "http://c.test"]
        mock_config.events_cache_ttl = 0
        mock_config.max_workers = 4

        barrier = threading.Barrier(3, timeout=2.0)

        def fetch(url):
            barrier.wait()
            return [{"alertname": url, "cluster": "p-aks", "triggered": 100}]

        mock_export.side_effect = fetch

        res = self.client.get("/api/events")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.get_json()), 3)

    @patch("monitors.prometheus.get_container_logs")
    @patch("monitors.prometheus.http_session.get")
    @patch("monitors.prometheus.Config")
    def test_prometheus_deduplicates_and_parallelizes_loki_logs(self, mock_config, prom_get, mock_loki):
        mock_config.prometheus_api = "http://prom.test/alerts"
        mock_config.ignore_alert_list = frozenset({"IgnoredAlert"})
        mock_config.loki_api = "http://loki.test/query_range"
        mock_config.request_timeout = 5.0
        mock_config.max_workers = 4

        prom_get.return_value = _mock_json_response({
            "data": {
                "alerts": [
                    {
                        "labels": {"alertname": "IgnoredAlert", "cluster": "p-aks", "pod": "pod-ignored"},
                        "annotations": {"summary": "ignore"},
                        "activeAt": "2020-11-14T10:28:59Z",
                    },
                    {
                        "labels": {"alertname": "Alert1", "cluster": "p-aks", "pod": "pod-a", "severity": "critical"},
                        "annotations": {"description": "first"},
                        "activeAt": "2020-11-14T10:28:59Z",
                    },
                    {
                        "labels": {"alertname": "Alert2", "cluster": "p-aks", "pod": "pod-a", "severity": "warning"},
                        "annotations": {"summary": "second"},
                        "activeAt": "2020-11-14T10:28:59Z",
                    },
                    {
                        "labels": {"alertname": "Alert3", "cluster": "d-aks", "pod": "pod-b", "severity": "warning"},
                        "annotations": {"summary": "third"},
                        "activeAt": "2020-11-14T10:28:59Z",
                    },
                ]
            }
        })

        barrier = threading.Barrier(2, timeout=2.0)

        def fetch_logs(pod, cluster):
            barrier.wait()
            return [f"log for {pod} in {cluster}"]

        mock_loki.side_effect = fetch_logs

        events = get_prometheus_events()
        self.assertEqual(len(events), 3)
        # pod-a appears twice, so Loki must only be called once per unique (pod, cluster) pair
        self.assertEqual(mock_loki.call_count, 2)
        self.assertEqual(events[0]["logs"], ["log for pod-a in p-aks"])
        self.assertEqual(events[1]["logs"], ["log for pod-a in p-aks"])
        self.assertIsNot(events[0]["logs"], events[1]["logs"])
        self.assertEqual(events[2]["logs"], ["log for pod-b in d-aks"])

    @patch("app.Config")
    @patch("app.get_prometheus_events")
    def test_exports_auth_and_cache_immutability(self, mock_prom, mock_config):
        mock_config.prometheus_api = "http://prom.test/alerts"
        mock_config.import_urls_list = []
        mock_config.export_secret = "s3cr3t"
        mock_config.deployment_name = "cluster-a"
        mock_config.events_cache_ttl = 10.0
        mock_config.max_workers = 4

        mock_prom.return_value = [
            {"alertname": "HighCPU", "cluster": "p-aks", "triggered": 1605349739}
        ]

        # Missing auth header should return 403, not 500
        self.assertEqual(self.client.get("/api/exports").status_code, 403)
        self.assertEqual(
            self.client.get("/api/exports", headers={"AUTHORIZATION": "Key wrong"}).status_code,
            403,
        )

        # Valid auth returns exported JSON with deployment_name as source
        res_export = self.client.get("/api/exports", headers={"AUTHORIZATION": "Key s3cr3t"})
        self.assertEqual(res_export.status_code, 200)
        self.assertEqual(res_export.content_type, "application/json")
        exported = res_export.get_json()
        self.assertEqual(exported[0]["source"], "cluster-a")
        self.assertEqual(exported[0]["triggered"], 1605349739)

        # Subsequent /api/events reads from cache without mutated triggered/source collisions
        res_events = self.client.get("/api/events")
        self.assertEqual(res_events.status_code, 200)
        ev = res_events.get_json()
        self.assertNotIn("source", ev[0])
        self.assertEqual(
            ev[0]["triggered"],
            time.strftime("%a, %d %H:%M", time.localtime(1605349739)),
        )
        self.assertEqual(mock_prom.call_count, 1)


if __name__ == "__main__":
    unittest.main()
