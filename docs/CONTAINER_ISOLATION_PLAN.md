# Container isolation implementation plan

## Status

Planning document plus a loopback-only execution broker proof of concept. No deployment configuration has been changed.

The current `docker-compose.yml` remains the active configuration. Do not use it for an untrusted or production environment until the isolation work below has been implemented and validated.

## Current architecture findings

The current Compose file:

- Mounts the host Docker socket into both the `darkmoon` and `opencode` services.
- Runs the `darkmoon` service as UID/GID 0.
- Uses host networking for `darkmoon`.
- Adds `NET_RAW` and `NET_ADMIN` to `darkmoon`.
- Mounts the host Kubernetes configuration into `darkmoon`.
- Mounts the host `workflows` directory read/write into `opencode`.

The MCP Docker client calls `docker.from_env()` and uses Docker's container and exec APIs to run commands in the `darkmoon` container. Therefore, simply deleting the Docker socket mount from `opencode` would break the present execution path. The host socket is also mounted into `darkmoon`; that service should not receive it unless a separately documented requirement is demonstrated.

## Security objective

The OpenCode/MCP control plane must not have access to the host's privileged Docker daemon. Scanning must take place in a dedicated, disposable execution environment whose compromise does not grant control of the user's workstation.

## Target architecture

1. **Control plane:** OpenCode and the MCP server handle sessions, workflow requests, policy decisions and result presentation. They have no host Docker socket mount and no host Kubernetes credentials.
2. **Execution broker:** A small, separately maintained service accepts authenticated, schema-validated job requests. It exposes a narrow API rather than arbitrary Docker API access. The broker validates job type, target scope, resource limits, timeouts and approved tool arguments.
3. **Isolated worker runtime:** The broker launches jobs in a dedicated rootless runtime or, preferably for the first local lab, a disposable Linux VM with its own container daemon. The runtime is not the workstation's host Docker daemon.
4. **Network policy:** All worker egress is forced through a policy enforcement point. Domain checks alone are insufficient: the resolved IP address must be checked at connection time, with redirects and alternate routes handled. Empty or invalid scope denies network access.
5. **Results channel:** Workers return bounded output and structured findings through the broker. They cannot mount arbitrary host paths or access user credentials.
6. **Custom workflows:** User-provided Python workflow modules are not imported into the privileged control plane. Custom workflows must be disabled by default or run as separately isolated, verified jobs.

A category-based Docker socket proxy is not an adequate replacement if it still permits arbitrary container creation or equivalent host-control operations.


## First broker prototype

A deliberately limited prototype now lives under `broker/`:

- `broker/server.py` exposes `GET /healthz` and authenticated `POST /v1/jobs`.
- It binds only to IPv4 loopback and requires a 256-bit hexadecimal bearer token.
- It accepts exactly one job type, `broker_self_test`, with exactly two fields: `job_type` and `request_id`.
- It launches a fixed local Python self-test using an argv array and `shell=False`; the caller cannot choose a command, target, arguments, environment, working directory, volume or Docker operation.
- It limits request body size, worker runtime and returned output; rejects unknown fields and duplicate JSON keys.

This is **not** yet an isolated worker or a production broker. It executes a fixed local process as the broker's current OS identity, has no TLS, no replay protection, no durable queue, no Docker/Podman integration, no target scope enforcement and no egress filtering. The loopback restriction is intentional. Do not expose it to another machine or container network.

The prototype's purpose is to validate the narrow request/response contract and CI tests before implementing a separate worker runtime inside a disposable VM.

## Implementation sequence

### Phase 1 — Inventory and interface definition

- Map every use of `docker.from_env()`, container lookup, exec creation, exec start and exec inspection.
- Identify which process requires which Docker operations.
- Define a versioned broker request/response schema.
- Define resource limits: maximum runtime, CPU, memory, process count, output size, disk use and concurrency.
- Document which scanner tools genuinely need raw sockets or other capabilities.

**Exit criteria:** all Docker API call sites and required capabilities are inventoried; broker API and threat model are reviewed.

### Phase 2 — Broker proof of concept

- Implement an authenticated broker API with a strict job schema. The initial loopback-only prototype exists under `broker/`.
- Reject unknown job types, unknown fields, out-of-scope targets and invalid limits.
- Do not expose a generic Docker API endpoint.
- Add unit and integration tests for authorization, malformed requests, replay, timeouts, cancellation and output caps.
- Use a disposable VM for the first execution backend.

**Exit criteria:** broker API tests pass; then demonstrate the broker process and its fixed self-test running in a disposable VM without any host Docker socket mounted. The first prototype alone does not satisfy this full exit criterion.

### Phase 3 — MCP integration

- Introduce a broker-backed execution client behind an explicit feature flag.
- Keep the existing Docker client only as a temporary compatibility backend, disabled by default in the hardened profile.
- Migrate health checks and workflows to broker operations.
- Ensure failure to contact the broker fails closed; do not silently fall back to the host Docker socket.

**Exit criteria:** MCP regression suite passes against the broker backend; no application container mounts the host Docker socket.

### Phase 4 — Compose hardening

After the broker backend exists and has passed integration tests:

- Remove host Docker socket mounts from application services.
- Remove `network_mode: host`; define explicit isolated networks and only publish required UI/API ports.
- Run application services as non-root users with read-only root filesystems where compatible.
- Drop all Linux capabilities by default; add individual capabilities only to a dedicated worker when a documented test requires them.
- Remove the Kubernetes configuration mount; provide short-lived, least-privilege credentials only for a specifically authorized Kubernetes job.
- Make writable custom workflow mounts opt-in and isolate them from the MCP process.
- Pin images by digest and use explicit health checks.

**Exit criteria:** Compose configuration inspection and automated policy tests confirm that application services have no host socket, host network, broad host credentials or unnecessary capabilities.

### Phase 5 — Lab validation

- Build images from the reviewed branch.
- Start the stack only inside a disposable Linux VM with no sensitive host folders or credentials mounted.
- Run harmless functional tests first.
- Test that out-of-scope domains and IPs, DNS rebinding simulations, redirects, malformed jobs, resource exhaustion and cancellation are denied or contained.
- Verify the worker cannot access the host Docker daemon, host filesystem, host Kubernetes credentials or unrelated LAN services.
- Record test evidence and residual risks.

**Exit criteria:** all security invariants are demonstrated by repeatable tests. Only then consider a limited authorized scanning trial.

## Explicit non-goals for the first phase

- Do not remove the Docker socket from the current default Compose file before a replacement execution backend is working.
- Do not run the current stack on a workstation with sensitive data, cloud credentials or Kubernetes credentials.
- Do not test against public or third-party targets. Initial functional testing must use an owned, disposable lab.
- Do not describe the Rust target-scope crate as active egress enforcement until it is connected to the actual worker network path.
- Do not merge the draft hardening work or mark it ready for review solely because CI is green.

## Current validation baseline

The latest CI runs on `hardening/security-baseline` passed all four jobs:

- Python regression gate (including MCP tests and Terminal Explorer data adapter tests)
- Terminal Explorer core tests
- Installer re-install warning test
- Rust formatting and Rust target policy unit tests

These results validate the checked-in test suite only. They do not validate a built image, the Compose runtime, the broker architecture or real network egress enforcement.
