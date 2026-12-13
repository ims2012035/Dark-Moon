# Execution broker prototype

## Purpose

This is the first implementation step for the container-isolation plan. It defines a narrow, authenticated job API and proves that the broker can run one harmless, fixed local self-test using an argument array and `shell=False`.

## Deliberate limitations

- The broker binds only to IPv4 loopback (`127.0.0.1`). It refuses wildcard and non-loopback addresses.
- The broker requires a 256-bit hexadecimal bearer token from `DARKMOON_BROKER_TOKEN`.
- The only accepted job is `broker_self_test`. It runs a fixed Python one-liner and accepts no target, executable, arguments, environment variables, working directory, volume, Docker API operation or user-supplied command.
- Request bodies are limited to 4 KiB. Duplicate JSON keys and unknown fields are rejected.
- The worker process has a fixed 3-second timeout and a 1 KiB output limit.
- The broker does **not** integrate with MCP, Docker, Podman, scanners, target scope or the network enforcement layer.
- This is a local proof of concept, not a production service or a security boundary. It has no TLS, distributed authentication, replay protection, durable queue, VM provisioning or OS-level worker sandbox.

Do not expose this listener to a LAN, the public Internet, or a shared container network. Do not put a real deployment token in source control.

## Run the prototype

Use a disposable Linux VM or development environment, not a machine holding production credentials.

Generate a temporary token:

```bash
python3 -c 'import secrets; print(secrets.token_hex(32))'
```

Export it in the current shell (replace the placeholder with the generated value):

```bash
export DARKMOON_BROKER_TOKEN='PASTE_THE_64_CHARACTER_HEX_TOKEN_HERE'
python3 -m broker.server
```

The server listens on `127.0.0.1:8765` by default.

In another terminal, check its health:

```bash
curl --fail http://127.0.0.1:8765/healthz
```

Submit the only allowed job:

```bash
curl --fail \
  -H "Authorization: Bearer $DARKMOON_BROKER_TOKEN" \
  -H "Content-Type: application/json" \
  --data '{"job_type":"broker_self_test","request_id":"manual-test-1"}' \
  http://127.0.0.1:8765/v1/jobs
```

Expected worker output is `darkmoon-worker-ok`. Stop the server with Ctrl+C.

## Run tests

From the repository root:

```bash
python3 -m unittest discover -s broker/tests -t . -v
```

All tests use loopback only and do not contact Docker or external targets.
