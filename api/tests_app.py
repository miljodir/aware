import gzip
import json
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from app import app, clear_events_cache
from loggers.loki import get_container_logs, strip_ansi_escape
from monitors.external import clear_external_cache, get_exported_events
from monitors.prometheus import get_prometheus_events
from utils import local_to_epoch_time


def _mock_json_response(payload, status_code=200, headers=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {}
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

    def test_strip_ansi_escape_and_bounded_cached_loki_query(self):
        self.assertEqual(strip_ansi_escape("plain log line"), "plain log line")
        self.assertEqual(strip_ansi_escape("\x1b[31merror\x1b[0m"), "error")

        with patch("loggers.loki.Config") as loki_cfg, patch("loggers.loki.http_session.get") as loki_get:
            loki_cfg.loki_api = "http://loki.test/query_range"
            loki_cfg.request_timeout = 5.0
            loki_cfg.loki_lookback_minutes = 30
            loki_cfg.loki_cache_ttl = 15.0
            loki_get.return_value = _mock_json_response({
                "data": {"result": [{"values": [["1", "\x1b[31mboom\x1b[0m"]]}]}
            })

            lines1 = get_container_logs("my-pod", "p-aks")
            self.assertEqual(lines1, ["boom"])
            params = loki_get.call_args.kwargs["params"]
            self.assertEqual(params["query"], '{cluster="p-aks",pod="my-pod"}')
            self.assertEqual(int(params["end"]) - int(params["start"]), 30 * 60 * 1_000_000_000)

            # Second call within TTL is served from cache
            lines2 = get_container_logs("my-pod", "p-aks")
            self.assertEqual(lines2, ["boom"])
            self.assertEqual(loki_get.call_count, 1)

            # Empty cluster uses empty regex matcher
            loki_get.return_value = _mock_json_response({"data": {"result": []}})
            get_container_logs("my-pod", "")
            self.assertEqual(
                loki_get.call_args.kwargs["params"]["query"],
                '{cluster=~"",pod="my-pod"}',
            )

    @patch("app.Config")
    @patch("monitors.prometheus.http_session.get")
    def test_events_sorting_and_conditional_etag(self, prometheus_get, mock_config):
        mock_config.prometheus_api = "http://prom.test/alerts"
        mock_config.import_urls_list = []
        mock_config.deployment_name = "test"
        mock_config.events_cache_ttl = 10.0
        mock_config.events_stale_ttl = 20.0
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
            self.assertEqual(res1.headers.get("Vary"), "Accept-Encoding")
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
    @patch("app.get_prometheus_events")
    def test_gzip_compression_and_etag_negotiation(self, mock_prom, mock_config):
        mock_config.prometheus_api = "http://prom.test/alerts"
        mock_config.import_urls_list = []
        mock_config.deployment_name = "test"
        mock_config.events_cache_ttl = 10.0
        mock_config.events_stale_ttl = 20.0
        mock_config.max_workers = 4

        mock_prom.return_value = [
            {
                "alertname": f"Alert{i}",
                "cluster": "p-aks",
                "namespace": "prod",
                "severity": "warning",
                "message": "Repeated alert message content to ensure payload exceeds gzip threshold",
                "triggered": 1605349739,
                "logs": ["log line " * 10],
            }
            for i in range(10)
        ]

        res_gzip = self.client.get("/api/events", headers={"Accept-Encoding": "gzip, deflate"})
        self.assertEqual(res_gzip.status_code, 200)
        self.assertEqual(res_gzip.headers.get("Content-Encoding"), "gzip")
        self.assertEqual(res_gzip.headers.get("Vary"), "Accept-Encoding")
        decompressed = json.loads(gzip.decompress(res_gzip.data).decode("utf-8"))
        self.assertEqual(len(decompressed), 10)

        gzip_etag = res_gzip.headers.get("ETag")
        res_304 = self.client.get(
            "/api/events",
            headers={"Accept-Encoding": "gzip", "If-None-Match": gzip_etag},
        )
        self.assertEqual(res_304.status_code, 304)

    @patch("app.Config")
    @patch("app.get_prometheus_events")
    def test_stale_while_revalidate_serves_immediately_and_refreshes_async(self, mock_prom, mock_config):
        mock_config.prometheus_api = "http://prom.test/alerts"
        mock_config.import_urls_list = []
        mock_config.deployment_name = "test"
        mock_config.events_cache_ttl = 0.05
        mock_config.events_stale_ttl = 5.0
        mock_config.max_workers = 4

        refresh_started = threading.Event()
        allow_refresh_finish = threading.Event()
        call_count = 0

        def fake_prom():
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return [{"alertname": "Initial", "cluster": "p-aks", "triggered": 100}]
            refresh_started.set()
            allow_refresh_finish.wait(timeout=2.0)
            return [{"alertname": "Refreshed", "cluster": "p-aks", "triggered": 200}]

        mock_prom.side_effect = fake_prom

        # Cold load populates snapshot
        res1 = self.client.get("/api/events")
        self.assertEqual(res1.get_json()[0]["alertname"], "Initial")

        # Wait past fresh TTL into stale window
        time.sleep(0.08)

        # Must return stale snapshot immediately while background refresh runs
        res2 = self.client.get("/api/events")
        self.assertEqual(res2.get_json()[0]["alertname"], "Initial")
        self.assertTrue(refresh_started.wait(timeout=2.0))

        # Let background refresh finish and verify next request sees refreshed snapshot
        allow_refresh_finish.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            res3 = self.client.get("/api/events")
            if res3.get_json()[0]["alertname"] == "Refreshed":
                break
            time.sleep(0.02)
        self.assertEqual(res3.get_json()[0]["alertname"], "Refreshed")

    @patch("monitors.external.Config")
    @patch("monitors.external.http_session.get")
    def test_external_import_uses_etag_conditional_requests(self, mock_get, mock_config):
        clear_external_cache()
        mock_config.export_secret = "sec"
        mock_config.request_timeout = 5.0

        payload = [{"alertname": "RemoteAlert", "cluster": "p-aks", "triggered": 100}]
        mock_get.side_effect = [
            _mock_json_response(payload, status_code=200, headers={"ETag": '"abc123"'}),
            _mock_json_response(None, status_code=304),
        ]

        res1 = get_exported_events("http://remote.test/api/exports")
        self.assertEqual(res1, payload)

        res2 = get_exported_events("http://remote.test/api/exports")
        self.assertEqual(res2, payload)
        self.assertEqual(mock_get.call_args_list[1].kwargs["headers"]["If-None-Match"], '"abc123"')

    @patch("app.Config")
    @patch("app.get_exported_events")
    def test_concurrent_source_fetching(self, mock_export, mock_config):
        mock_config.prometheus_api = None
        mock_config.import_urls_list = ["http://a.test", "http://b.test", "http://c.test"]
        mock_config.deployment_name = "test"
        mock_config.events_cache_ttl = 0
        mock_config.events_stale_ttl = 0
        mock_config.max_workers = 4

        barrier = threading.Barrier(3, timeout=2.0)

        def fetch(url):
            barrier.wait()
            return [{"alertname": url, "cluster": "p-aks", "triggered": 100}]

        mock_export.side_effect = fetch

        res = self.client.get("/api/events")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.get_json()), 3)

    @patch("monitors.prometheus.http_session.get")
    @patch("monitors.prometheus.Config")
    def test_prometheus_defers_loki_logs_and_attaches_pod(self, mock_config, prom_get):
        mock_config.prometheus_api = "http://prom.test/alerts"
        mock_config.ignore_alert_list = frozenset({"IgnoredAlert"})
        mock_config.loki_api = "http://loki.test/query_range"
        mock_config.request_timeout = 5.0

        prom_get.return_value = _mock_json_response({
            "data": {
                "alerts": [
                    {
                        "labels": {"alertname": "IgnoredAlert", "cluster": "p-aks", "pod": "pod-ignored"},
                        "annotations": {"summary": "ignore"},
                        "activeAt": "2020-11-14T10:28:59Z",
                    },
                    {
                        "labels": {"alertname": "PodAlert", "cluster": "p-aks", "pod": "pod-a", "severity": "critical"},
                        "annotations": {"description": "pod issue"},
                        "activeAt": "2020-11-14T10:28:59Z",
                    },
                    {
                        "labels": {"alertname": "NodeAlert", "cluster": "d-aks", "severity": "warning"},
                        "annotations": {"summary": "node issue"},
                        "activeAt": "2020-11-14T10:28:59Z",
                    },
                ]
            }
        })

        events = get_prometheus_events()
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["pod"], "pod-a")
        self.assertNotIn("logs", events[0])
        self.assertNotIn("pod", events[1])
        self.assertEqual(events[1]["logs"], ["No logs..."])

    @patch("app.get_container_logs")
    @patch("app.Config")
    def test_logs_endpoint_validation_and_etag(self, mock_config, mock_loki):
        mock_config.loki_api = "http://loki.test/query_range"
        mock_loki.return_value = ["line 1", "line 2"]

        # Missing or invalid params return 400
        self.assertEqual(self.client.get("/api/logs").status_code, 400)
        self.assertEqual(self.client.get('/api/logs?pod=bad"pod&cluster=p-aks').status_code, 400)
        self.assertEqual(self.client.get("/api/logs?pod=my-pod&cluster=bad}cluster").status_code, 400)

        res = self.client.get("/api/logs?pod=my-pod&cluster=p-aks")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), ["line 1", "line 2"])
        etag = res.headers.get("ETag")
        self.assertIsNotNone(etag)
        mock_loki.assert_called_once_with("my-pod", "p-aks")

        res_304 = self.client.get("/api/logs?pod=my-pod&cluster=p-aks", headers={"If-None-Match": etag})
        self.assertEqual(res_304.status_code, 304)

        # When Loki is not configured, returns default message without calling Loki
        mock_config.loki_api = None
        res_disabled = self.client.get("/api/logs?pod=my-pod&cluster=p-aks")
        self.assertEqual(res_disabled.status_code, 200)
        self.assertEqual(res_disabled.get_json(), ["No logs..."])

    @patch("app.Config")
    @patch("app.get_prometheus_events")
    def test_exports_auth_etag_and_cache_immutability(self, mock_prom, mock_config):
        mock_config.prometheus_api = "http://prom.test/alerts"
        mock_config.import_urls_list = []
        mock_config.export_secret = "s3cr3t"
        mock_config.deployment_name = "cluster-a"
        mock_config.events_cache_ttl = 10.0
        mock_config.events_stale_ttl = 20.0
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

        # Valid auth returns exported JSON with deployment_name as source and ETag
        res_export = self.client.get("/api/exports", headers={"AUTHORIZATION": "Key s3cr3t"})
        self.assertEqual(res_export.status_code, 200)
        self.assertEqual(res_export.content_type, "application/json")
        export_etag = res_export.headers.get("ETag")
        self.assertIsNotNone(export_etag)
        exported = res_export.get_json()
        self.assertEqual(exported[0]["source"], "cluster-a")
        self.assertEqual(exported[0]["triggered"], 1605349739)

        # Conditional /api/exports returns 304
        res_export_304 = self.client.get(
            "/api/exports",
            headers={"AUTHORIZATION": "Key s3cr3t", "If-None-Match": export_etag},
        )
        self.assertEqual(res_export_304.status_code, 304)

        # Subsequent /api/events reads from pre-rendered snapshot without mutated triggered/source collisions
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
