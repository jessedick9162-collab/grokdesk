import http.client
import json
import threading
import time
import unittest
from unittest import mock
from http.server import ThreadingHTTPServer

from grokdesk import web


class WebApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        cls.addClassCleanup(cls.server.server_close)
        cls.port = cls.server.server_address[1]
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        # cleanups run LIFO: shutdown, then join the thread, then close the socket
        cls.addClassCleanup(cls.server_thread.join, 5)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        self._wait_idle()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def post(self, obj):
        body = obj if isinstance(obj, (bytes, str)) else json.dumps(obj)
        status, data = self.request("POST", "/api/start", body)
        return status, json.loads(data)

    def state(self, since=0):
        status, data = self.request("GET", f"/api/state?since={since}")
        self.assertEqual(status, 200)
        return json.loads(data)

    def _wait_idle(self, timeout=30):
        deadline = time.monotonic() + timeout
        while web.SESSION.status == "running":
            if time.monotonic() >= deadline:
                self.fail("previous run did not finish before test setup")
            time.sleep(0.05)

    def wait_done(self, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            s = self.state()
            if s["status"] != "running":
                return s
            time.sleep(0.05)
        self.fail("run did not finish")

    def test_index_and_routes(self):
        status, data = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"GROK DESK", data)
        self.assertIn(b"offline simulation", data)
        self.assertEqual(self.request("GET", "/favicon.ico")[0], 204)
        self.assertEqual(self.request("GET", "/nope")[0], 404)
        self.assertEqual(self.request("POST", "/nope", "{}")[0], 404)

    def test_rejects_invalid_params(self):
        bad = [{"hours": 0}, {"hours": "abc"}, {"hours": None}, {"tph": 999}, {"start": -1},
               {"start": "nan"}, {"delay": 5}, {"seed": -3}, "notjson", "[1, 2]"]
        before = self.state()["run_id"]
        for payload in bad:
            with self.subTest(payload=payload):
                status, body = self.post(payload)
                self.assertEqual(status, 400)
                self.assertIn("error", body)
        self.assertEqual(self.state()["run_id"], before)     # nothing was started

    def test_negative_content_length_does_not_hang(self):
        with mock.patch.object(web.SESSION, "start", return_value=True) as start:
            status, _ = self.request("POST", "/api/start", "{}", {"Content-Length": "-1"})
        self.assertEqual(status, 200)
        start.assert_called_once()

    def test_run_matches_cli_and_resets(self):
        status, body = self.post({"hours": 72, "delay": 0, "seed": 42})
        self.assertEqual((status, body["started"]), (200, True))
        s = self.wait_done()
        self.assertEqual(s["status"], "done")
        self.assertEqual(s["total"], 72)
        self.assertEqual(s["summary"]["net"], 115.28)      # same as `python -m grokdesk --seed 42`
        self.assertEqual(len(s["roster"]), 19)
        self.assertEqual(s["summary"]["firings"], len(s["firings"]))
        self.assertEqual(len(self.state(since=70)["history"]), 2)

        self.post({"hours": 2, "delay": 0, "seed": 1})
        s2 = self.wait_done()
        self.assertEqual(s2["total"], 2)
        self.assertEqual(s2["run_id"], s["run_id"] + 1)

    def test_concurrent_run_rejected(self):
        self.assertEqual(self.post({"hours": 5, "delay": 0.05, "seed": 1})[0], 200)
        status, body = self.post({"hours": 1, "delay": 0})
        self.assertEqual(status, 409)
        self.assertIn("already in progress", body["error"])
        self.wait_done()

    def test_state_since_is_tolerant(self):
        for since in ("abc", "-5", "9999"):
            with self.subTest(since=since):
                status, _ = self.request("GET", f"/api/state?since={since}")
                self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
