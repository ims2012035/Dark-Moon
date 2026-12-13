"""Loopback-only execution broker proof of concept.

This prototype intentionally supports one harmless, fixed self-test job. It
does not expose Docker APIs, execute caller-supplied commands, access targets,
or provide a production isolation boundary.
"""

from __future__ import annotations

import hmac
import http.server
import ipaddress
import json
import logging
import os
import re
import subprocess
import sys
from typing import Any


LOGGER = logging.getLogger("darkmoon.execution_broker")

MAX_BODY_BYTES = 4096
MAX_OUTPUT_BYTES = 1024
MAX_JOB_TIMEOUT_SECONDS = 3
SELF_TEST_JOB = "broker_self_test"
SELF_TEST_PROGRAM = "print('darkmoon-worker-ok')"
SELF_TEST_OUTPUT = "darkmoon-worker-ok\n"
TOKEN_PATTERN = re.compile(r"[A-Fa-f0-9]{64,}")
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")


class RequestError(ValueError):
    """A client request failed strict schema validation."""


def validate_bind_host(host: str) -> str:
    """Only permit IPv4 loopback during the prototype phase."""
    try:
        address = ipaddress.IPv4Address(host)
    except ipaddress.AddressValueError as exc:
        raise ValueError("broker host must be an IPv4 loopback address") from exc
    if not address.is_loopback:
        raise ValueError("broker host must be an IPv4 loopback address")
    return str(address)


def validate_token(token: str) -> str:
    """Require a 256-bit hex token; never generate or log one automatically."""
    if not isinstance(token, str) or TOKEN_PATTERN.fullmatch(token) is None:
        raise ValueError("DARKMOON_BROKER_TOKEN must be at least 64 hexadecimal characters")
    return token


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RequestError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def _parse_job_request(payload: bytes) -> dict[str, str]:
    try:
        decoded = payload.decode("utf-8")
        body = json.loads(decoded, object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError, RequestError) as exc:
        raise RequestError("request body must be valid UTF-8 JSON without duplicate fields") from exc

    if not isinstance(body, dict):
        raise RequestError("request body must be a JSON object")

    required_fields = {"job_type", "request_id"}
    if set(body) != required_fields:
        raise RequestError("request must contain exactly job_type and request_id")

    job_type = body["job_type"]
    request_id = body["request_id"]
    if not isinstance(job_type, str) or not job_type or len(job_type) > 64:
        raise RequestError("job_type must be a non-empty string of at most 64 characters")
    if not isinstance(request_id, str) or REQUEST_ID_PATTERN.fullmatch(request_id) is None:
        raise RequestError("request_id must contain 1-64 letters, digits, underscores or hyphens")

    return {"job_type": job_type, "request_id": request_id}


def _run_self_test() -> dict[str, Any]:
    """Run a fixed, non-networked child process with no shell and minimal env."""
    try:
        completed = subprocess.run(
            [sys.executable, "-I", "-c", SELF_TEST_PROGRAM],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=MAX_JOB_TIMEOUT_SECONDS,
            check=False,
            shell=False,
            close_fds=True,
            cwd=os.path.dirname(os.path.abspath(__file__)),
            env={"PATH": os.defpath, "PYTHONIOENCODING": "utf-8"},
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("self-test job exceeded its fixed timeout") from exc
    except OSError as exc:
        LOGGER.error("fixed self-test process could not be started: %s", exc.__class__.__name__)
        raise RuntimeError("self-test worker could not be started") from exc

    if len(completed.stdout) > MAX_OUTPUT_BYTES or len(completed.stderr) > MAX_OUTPUT_BYTES:
        raise RuntimeError("self-test worker output exceeded the configured limit")
    if completed.returncode != 0 or completed.stdout.decode("utf-8", errors="replace") != SELF_TEST_OUTPUT:
        raise RuntimeError("self-test worker returned an unexpected result")

    return {
        "exit_code": completed.returncode,
        "stdout": SELF_TEST_OUTPUT,
    }


class BrokerHTTPServer(http.server.ThreadingHTTPServer):
    """Small threaded HTTP server restricted to IPv4 loopback."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16

    def __init__(self, server_address: tuple[str, int], token: str):
        host, port = server_address
        safe_host = validate_bind_host(host)
        self.token = validate_token(token)
        super().__init__((safe_host, port), BrokerRequestHandler)


class BrokerRequestHandler(http.server.BaseHTTPRequestHandler):
    server: BrokerHTTPServer
    protocol_version = "HTTP/1.1"
    server_version = "DarkMoonBroker/0.1"
    sys_version = ""

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, _format: str, *_args: Any) -> None:
        # Do not emit request headers or bearer credentials into logs.
        return

    def _send_json(self, status: int, document: dict[str, Any]) -> None:
        payload = json.dumps(document, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)
        self.close_connection = True

    def _authorized(self) -> bool:
        values = self.headers.get_all("Authorization", [])
        if len(values) != 1:
            return False
        scheme, separator, supplied = values[0].partition(" ")
        if scheme.lower() != "bearer" or separator != " " or not supplied:
            return False
        return hmac.compare_digest(supplied.encode("utf-8"), self.server.token.encode("utf-8"))

    def do_GET(self) -> None:
        if self.path != "/healthz":
            self._send_json(404, {"error": "not_found"})
            return
        self._send_json(200, {"status": "ok", "mode": "loopback_prototype"})

    def do_POST(self) -> None:
        if self.path != "/v1/jobs":
            self._send_json(404, {"error": "not_found"})
            return

        if not self._authorized():
            self._send_json(401, {"error": "unauthorized"})
            return

        if self.headers.get("Transfer-Encoding") is not None:
            self._send_json(400, {"error": "transfer_encoding_not_supported"})
            return

        content_types = self.headers.get_all("Content-Type", [])
        if len(content_types) != 1 or content_types[0].split(";", 1)[0].strip().lower() != "application/json":
            self._send_json(415, {"error": "content_type_must_be_application_json"})
            return

        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or re.fullmatch(r"[0-9]{1,8}", lengths[0].strip()) is None:
            self._send_json(400, {"error": "invalid_content_length"})
            return

        content_length = int(lengths[0])
        if content_length < 1:
            self._send_json(400, {"error": "empty_request"})
            return
        if content_length > MAX_BODY_BYTES:
            self._send_json(413, {"error": "request_too_large"})
            return

        try:
            payload = self.rfile.read(content_length)
            if len(payload) != content_length:
                raise RequestError("incomplete request body")
            request = _parse_job_request(payload)
        except (RequestError, TimeoutError, OSError):
            self._send_json(400, {"error": "invalid_request"})
            return

        # This is the complete job allowlist for the prototype. No user-provided
        # target, executable, argv, environment, working directory or mount is accepted.
        if request["job_type"] != SELF_TEST_JOB:
            self._send_json(422, {"error": "unsupported_job"})
            return

        try:
            result = _run_self_test()
        except TimeoutError:
            self._send_json(504, {"error": "worker_timeout"})
            return
        except RuntimeError:
            self._send_json(503, {"error": "worker_failure"})
            return

        self._send_json(
            200,
            {
                "request_id": request["request_id"],
                "status": "completed",
                "result": result,
            },
        )


def load_config() -> tuple[str, int, str]:
    host = validate_bind_host(os.getenv("DARKMOON_BROKER_HOST", "127.0.0.1"))
    raw_port = os.getenv("DARKMOON_BROKER_PORT", "8765")
    if not raw_port.isdigit():
        raise ValueError("DARKMOON_BROKER_PORT must be an integer")
    port = int(raw_port)
    if not 1 <= port <= 65535:
        raise ValueError("DARKMOON_BROKER_PORT must be between 1 and 65535")
    token = validate_token(os.getenv("DARKMOON_BROKER_TOKEN", ""))
    return host, port, token


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    host, port, token = load_config()
    with BrokerHTTPServer((host, port), token) as server:
        LOGGER.info("loopback-only execution broker prototype listening on %s:%s", host, port)
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            LOGGER.info("shutdown requested")


if __name__ == "__main__":
    main()
