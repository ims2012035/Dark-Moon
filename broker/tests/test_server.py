import http.client
import json
import threading
import unittest
from unittest import mock

from broker.server import (
    BrokerHTTPServer,
    SELF_TEST_OUTPUT,
    validate_bind_host,
    validate_token,
)


TEST_TOKEN = "a" * 64


class ExecutionBrokerHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = BrokerHTTPServer(("127.0.0.1", 0), TEST_TOKEN)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.host, cls.port = cls.server.server_address

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def request(self, method, path, body=None, token=TEST_TOKEN, headers=None):
        connection = http.client.HTTPConnection(self.host, self.port, timeout=5)
        request_headers = dict(headers or {})
        if body is not None:
            request_headers.setdefault("Content-Type", "application/json")
            request_headers.setdefault("Content-Length", str(len(body)))
        if token is not None:
            request_headers["Authorization"] = f"Bearer {token}"
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        raw = response.read()
        result = json.loads(raw) if raw else None
        status = response.status
        connection.close()
        return status, result

    def post_document(self, document, **kwargs):
        return self.request(
            "POST",
            "/v1/jobs",
            body=json.dumps(document).encode("utf-8"),
            **kwargs,
        )

    def test_health_endpoint_reports_only_static_status(self):
        status, result = self.request("GET", "/healthz", token=None)
        self.assertEqual(status, 200)
        self.assertEqual(result, {"status": "ok", "mode": "loopback_prototype"})

    def test_unknown_route_is_not_found(self):
        status, result = self.request("GET", "/admin", token=None)
        self.assertEqual(status, 404)
        self.assertEqual(result, {"error": "not_found"})

    def test_job_endpoint_requires_bearer_token(self):
        status, result = self.post_document(
            {"job_type": "broker_self_test", "request_id": "test-1"},
            token=None,
        )
        self.assertEqual(status, 401)
        self.assertEqual(result, {"error": "unauthorized"})

    def test_job_endpoint_rejects_wrong_bearer_token(self):
        status, result = self.post_document(
            {"job_type": "broker_self_test", "request_id": "test-1"},
            token="b" * 64,
        )
        self.assertEqual(status, 401)
        self.assertEqual(result, {"error": "unauthorized"})

    def test_fixed_self_test_job_completes(self):
        status, result = self.post_document(
            {"job_type": "broker_self_test", "request_id": "test-2"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["request_id"], "test-2")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["result"]["exit_code"], 0)
        self.assertEqual(result["result"]["stdout"], SELF_TEST_OUTPUT)

    def test_unknown_job_type_is_rejected_without_running_worker(self):
        with mock.patch("broker.server._run_self_test") as run_job:
            status, result = self.post_document(
                {"job_type": "arbitrary_command", "request_id": "test-3"}
            )
        self.assertEqual(status, 422)
        self.assertEqual(result, {"error": "unsupported_job"})
        run_job.assert_not_called()

    def test_unknown_request_field_is_rejected(self):
        with mock.patch("broker.server._run_self_test") as run_job:
            status, result = self.post_document(
                {
                    "job_type": "broker_self_test",
                    "request_id": "test-4",
                    "command": "touch /tmp/should-not-execute",
                }
            )
        self.assertEqual(status, 400)
        self.assertEqual(result, {"error": "invalid_request"})
        run_job.assert_not_called()

    def test_invalid_request_id_is_rejected(self):
        with mock.patch("broker.server._run_self_test") as run_job:
            status, result = self.post_document(
                {"job_type": "broker_self_test", "request_id": "bad;id"}
            )
        self.assertEqual(status, 400)
        self.assertEqual(result, {"error": "invalid_request"})
        run_job.assert_not_called()

    def test_duplicate_json_fields_are_rejected(self):
        body = b'{"job_type":"broker_self_test","job_type":"arbitrary_command","request_id":"test-5"}'
        status, result = self.request("POST", "/v1/jobs", body=body)
        self.assertEqual(status, 400)
        self.assertEqual(result, {"error": "invalid_request"})

    def test_oversized_request_is_rejected(self):
        body = b"x" * 4097
        status, result = self.request("POST", "/v1/jobs", body=body)
        self.assertEqual(status, 413)
        self.assertEqual(result, {"error": "request_too_large"})

    def test_wrong_content_type_is_rejected(self):
        body = b'{"job_type":"broker_self_test","request_id":"test-6"}'
        status, result = self.request(
            "POST",
            "/v1/jobs",
            body=body,
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(status, 415)
        self.assertEqual(result, {"error": "content_type_must_be_application_json"})

    def test_chunked_transfer_encoding_is_rejected(self):
        status, result = self.request(
            "POST",
            "/v1/jobs",
            body=None,
            headers={
                "Content-Type": "application/json",
                "Transfer-Encoding": "chunked",
            },
        )
        self.assertEqual(status, 400)
        self.assertEqual(result, {"error": "transfer_encoding_not_supported"})

    def test_server_rejects_non_loopback_binding(self):
        with self.assertRaises(ValueError):
            validate_bind_host("0.0.0.0")
        with self.assertRaises(ValueError):
            validate_bind_host("192.0.2.10")
        self.assertEqual(validate_bind_host("127.0.0.1"), "127.0.0.1")

    def test_token_must_be_256_bit_hex(self):
        self.assertEqual(validate_token(TEST_TOKEN), TEST_TOKEN)
        with self.assertRaises(ValueError):
            validate_token("short-token")
        with self.assertRaises(ValueError):
            validate_token("z" * 64)


if __name__ == "__main__":
    unittest.main()
