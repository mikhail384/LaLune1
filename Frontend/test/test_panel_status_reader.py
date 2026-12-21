"""No VPS/credentials needed. Exercises the exact script bundled into SSH."""
from contextlib import contextmanager, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock

source = Path(__file__).resolve().parents[1] / "updater/panel-status.py"
spec = importlib.util.spec_from_file_location("panel_status", source)
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)
secret = "a_synthetic_administrator_token"
base = {"schema": 1, "mode": "bootstrap", "state": "done"}


@contextmanager
def endpoint(response, status=200):
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers["Authorization"]))
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/must-not-follow")
            self.end_headers()
            self.wfile.write(json.dumps(response).encode())
        def log_message(self, *_):
            pass
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        task = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": .015})
        task.start()
        try:
            yield httpd.server_port, requests
        finally:
            httpd.shutdown()
            task.join()


class ReaderTest(unittest.TestCase):
    def test_only_read_safe_endpoint_and_only_return_allowed_values(self):
        obj = {**base, "items": [
            {"protocol": "RoVS", "state": "done", "service": "active", "management": "confirmed",
             "result": {"token": "private-fixture"}, "note": "private note", "address": "private endpoint"},
            {"protocol": "MRTT", "state": "retained", "service": "present", "management": "confirmed"},
            {"protocol": "Soar", "state": "needs_setup", "service": "not_specified"},
            {"protocol": "private-fixture", "state": "done"}, {"protocol": "RoVS", "state": "done"},
        ]}
        with endpoint(obj) as (port, requests), redirect_stdout(io.StringIO()) as out:
            reader.observe(port, secret, pause=lambda _: self.fail("terminal state polled again"))
        self.assertEqual(requests, [("/api/host/bootstrap-status", "Bearer " + secret)])
        line = out.getvalue()
        self.assertTrue(line.startswith(reader.MARK))
        self.assertEqual(json.loads(line[len(reader.MARK):]), {"job": "done", "items": [
            ["RoVS", "done", "active", True], ["MRTT", "retained", "present", False],
            ["Soar", "needs_setup", "not_specified", False]]})
        for forbidden in ("private", secret, "result", "address", "token"):
            self.assertNotIn(forbidden, line)

    def test_old_unsupported_and_redirect_do_not_trigger_fallback_or_retries(self):
        for status, body in [(404, {}), (302, {}), (200, {"schema": 9, "mode": "bootstrap", "state": "done", "items": []})]:
            with self.subTest(status=status), endpoint(body, status) as (port, req), redirect_stdout(io.StringIO()) as out:
                reader.observe(port, secret)
                self.assertEqual(len(req), 1)
                self.assertIn('"unavailable"', out.getvalue())

    def test_updates_are_bounded_and_do_not_repeat_identical_status(self):
        running = {"job": "running", "items": []}
        final = {"job": "done", "items": []}
        for values, expected_calls, expected_emissions in [([running]*10, 6, 1), ([running,running,final],3,2)]:
            check, emit, pause = Mock(side_effect=values), Mock(), Mock()
            reader.observe(8000, secret, probe=check, report=emit, pause=pause)
            self.assertEqual(check.call_count, expected_calls)
            self.assertEqual(emit.call_count, expected_emissions)
            self.assertEqual(pause.call_count, expected_calls-1)

    def test_invalid_or_unreachable_panel_never_echoes_credentials(self):
        with redirect_stdout(io.StringIO()) as output:
            reader.observe(1, secret, probe=Mock(side_effect=OSError(secret)))
        self.assertNotIn(secret, output.getvalue())
        factory = Mock(side_effect=AssertionError("not allowed to connect"))
        for port, token in ((0, secret), (70000, secret), (80, "invalid")):
            self.assertIsNone(reader.snapshot(port, token, connection=factory))
        factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
