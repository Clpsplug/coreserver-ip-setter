"""Runs against a local fake server only; never against Coreserver."""

import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import main

ACCEPTED = '{"status_code": 200}'
REJECTED = '{"status_code": 400, "error_message": "nope"}'


class FakeServer(BaseHTTPRequestHandler):
    calls: list[str] = []
    api_answer = ACCEPTED
    monitor_answer = "OK"

    def answer(self, body: str) -> None:
        self.calls.append(f"{self.command} {self.path}")
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self) -> None:
        self.answer(self.monitor_answer)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.answer(self.api_answer)

    def log_message(self, *args) -> None:
        pass


class AlertTest(unittest.TestCase):
    def setUp(self) -> None:
        server = HTTPServer(("127.0.0.1", 0), FakeServer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"

        FakeServer.calls = []
        FakeServer.api_answer = ACCEPTED
        FakeServer.monitor_answer = "OK"

        # Logs go to a scratch folder.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)

        env = {
            "CS_USER": "user",
            "CS_SERVER": "server",
            "API_KEY": "key",
            "HEALTHCHECK_URL": f"{base}/secret-id",
            "NO_PROXY": "127.0.0.1",
        }
        for patch in (
            mock.patch.dict(os.environ, env),
            mock.patch.object(main, "api_endpoint", base),
            mock.patch.object(main, "get_own_ip", return_value="192.0.2.1"),
            mock.patch.object(main, "RETRY_WAIT_SECONDS", 0),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def posts(self) -> int:
        return sum(call.startswith("POST") for call in FakeServer.calls)

    def test_success_is_reported(self) -> None:
        self.assertEqual(main.main(), 0)
        self.assertEqual(self.posts(), 1)
        self.assertEqual(FakeServer.calls[-1], "GET /secret-id")

    def test_failure_is_reported_once_after_all_attempts(self) -> None:
        FakeServer.api_answer = REJECTED
        self.assertEqual(main.main(), 1)
        self.assertEqual(self.posts(), main.MAX_ATTEMPTS)
        self.assertEqual(FakeServer.calls[-1], "GET /secret-id/fail")
        self.assertEqual(len(FakeServer.calls), main.MAX_ATTEMPTS + 1)

    def test_missing_setting_is_reported(self) -> None:
        os.environ["API_KEY"] = ""
        self.assertEqual(main.main(), 1)
        self.assertEqual(FakeServer.calls, ["GET /secret-id/fail"])

    def test_crash_is_reported(self) -> None:
        with mock.patch.object(main, "register_ip", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                main.main()
        self.assertEqual(FakeServer.calls, ["GET /secret-id/fail"])

    def test_monitor_trouble_is_logged_without_the_url(self) -> None:
        FakeServer.monitor_answer = "OK (not found)"
        self.assertEqual(main.main(), 0)
        with open("err.log", encoding="utf8") as fp:
            logged = fp.read()
        self.assertIn("Could not report to the monitor", logged)
        self.assertNotIn("secret-id", logged)

    def test_works_without_a_monitor(self) -> None:
        os.environ["HEALTHCHECK_URL"] = ""
        self.assertEqual(main.main(), 0)
        self.assertEqual(len(FakeServer.calls), 1)


if __name__ == "__main__":
    unittest.main()
