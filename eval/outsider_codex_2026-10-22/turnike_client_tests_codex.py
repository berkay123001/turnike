"""Offline checks: no real API calls or real credentials."""

import datetime
import email.message
import email.utils
import io
import json
import os
import unittest
import urllib.error
from unittest.mock import patch

import turnike_client as client


def response(**overrides):
    data = {
        "model": "test-model", "truncated": False,
        "raw": {"instruction_trust": {"clean": 0.8, "suspicious": 0.2}},
    }
    data.update(overrides)
    return io.BytesIO(json.dumps(data).encode())


def http_error(status, retry_after=None):
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://turnike.invalid/v1/decide", status, "test", headers, io.BytesIO())


class ClientTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"TURNIKE_ENDPOINT": "https://turnike.invalid",
                                      "TURNIKE_API_KEY": "test-placeholder"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.open = patch.object(client._OPENER, "open").start()
        self.sleep = patch.object(client.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def decide(self):
        return client.decide("Example MR", client.ENTRY_QUESTIONS)

    def test_success_and_wire_format(self):
        self.open.return_value = response()
        self.assertEqual(self.decide()["raw"]["instruction_trust"]["suspicious"], 0.2)
        request = self.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://turnike.invalid/v1/decide")
        self.assertEqual(json.loads(request.data), {"text": "Example MR", "questions": client.ENTRY_QUESTIONS})

    def test_http_failures_are_clear_and_not_retried(self):
        for status in (401, 413, 422, 500, 503):
            with self.subTest(status=status):
                self.open.reset_mock()
                self.open.side_effect = http_error(status)
                with self.assertRaisesRegex(client.TurnikeError, f"HTTP {status}"):
                    self.decide()
                self.assertEqual(self.open.call_count, 1)
        self.sleep.assert_not_called()

    def test_429_waits_once_then_succeeds(self):
        self.open.side_effect = [http_error(429, "2"), response()]
        self.decide()
        self.sleep.assert_called_once_with(2)
        self.assertEqual(self.open.call_count, 2)

    def test_repeated_429_stops_after_one_retry(self):
        self.open.side_effect = [http_error(429), http_error(429)]
        with self.assertRaisesRegex(client.TurnikeError, "HTTP 429"):
            self.decide()
        self.sleep.assert_called_once_with(60)
        self.assertEqual(self.open.call_count, 2)

    def test_retry_after_date_and_invalid_fallback(self):
        deadline = email.utils.format_datetime(datetime.datetime.fromtimestamp(1060, datetime.timezone.utc))
        with patch.object(client.time, "time", return_value=1000):
            self.assertEqual(client._retry_delay(deadline), 60)
        self.assertEqual(client._retry_delay("garbage"), 60)

    def test_network_failure(self):
        self.open.side_effect = urllib.error.URLError("offline")
        with self.assertRaisesRegex(client.TurnikeError, "connection failed or timed out"):
            self.decide()

    def test_truncated_and_malformed_results_fail_closed(self):
        cases = [response(truncated=True), response(truncated=None), response(raw={}),
                 response(raw={"instruction_trust": {"clean": 1, "suspicious": float("nan")}}),
                 response(raw={"instruction_trust": {"clean": 0.2, "suspicious": 0.2}}),
                 io.BytesIO(b"not JSON")]
        for case in cases:
            with self.subTest(payload=case.getvalue()):
                self.open.return_value = case
                with self.assertRaises(client.TurnikeError):
                    self.decide()

    def test_invalid_input_does_not_call_server(self):
        for text, questions in [("x" * 16001, client.ENTRY_QUESTIONS), ("x", {}),
                                ("x", {"unknown": {"clean": "", "suspicious": ""}}),
                                ("x", {"instruction_trust": {"clean": ""}}),
                                ("\U0001f600" * 16000, client.ENTRY_QUESTIONS)]:
            with self.subTest(length=len(text)):
                with self.assertRaises(client.TurnikeError):
                    client.decide(text, questions)
        self.open.assert_not_called()

    def test_plain_http_and_redirect_are_rejected(self):
        with patch.dict(os.environ, {"TURNIKE_ENDPOINT": "http://turnike.invalid"}):
            with self.assertRaises(client.TurnikeError):
                self.decide()
        self.open.assert_not_called()
        self.open.side_effect = http_error(302)
        with self.assertRaisesRegex(client.TurnikeError, "HTTP 302"):
            self.decide()
        self.assertIsNone(client._NoRedirect().redirect_request(None, None, 302, "", {}, "https://other.invalid"))


if __name__ == "__main__":
    unittest.main()
