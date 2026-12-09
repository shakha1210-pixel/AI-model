# Isolated Code Sandbox — Architecture Proposal

Status: **Design only — not implemented; arbitrary code execution remains disabled.**

Last reviewed: 2026-12-09

The API/worker message format, scoped capabilities, idempotency, leases, fencing, cancellation, and result validation are specified in [Sandbox Job Protocol](SANDBOX_JOB_PROTOCOL.md). That document is also design-only; no queue or execution path is implemented.

## 1. Security objective

Execute user-supplied Python only in a disposable execution environment that is isolated from the Apeiron API, its database, credentials, host filesystem, and other users' jobs. The API process must never call `exec`, `eval`, `subprocess`, or an in-process Python interpreter with user-controlled source.

A feature flag or operator confirmation is not a sandbox. Do not enable code execution until every launch gate in this document has been independently verified.

## 2. Proposed topology

```text
Browser
  | authenticated HTTPS request
  v
Apeiron FastAPI
  | validate owner, quotas, source size, idempotency
  | enqueue opaque job metadata + source payload
  v
Private Redis queue (TLS/auth, private network)
  |
  v
Dedicated sandbox worker host / VM (not the API host)
  | validates job schema and limits again
  | creates one disposable sandbox per job
  v
gVisor (runsc) OCI runtime or Firecracker microVM
  | no network, no host mounts, no secrets
  | bounded CPU / RAM / PIDs / disk / wall time / output
  v
Result collector -> bounded, sanitized result -> API
```

The API must not mount or receive access to `/var/run/docker.sock`, containerd sockets, a host root filesystem, or a privileged runtime control socket. The worker control plane stays on a private network and accepts only authenticated, schema-validated job messages. Prefer a dedicated worker VM; do not co-locate it with the public API process.

## 3. Isolation profile

Preferred first implementation: a dedicated worker VM using an OCI runtime configured with gVisor (`runsc`). Evaluate Firecracker microVMs as a stronger isolation option if operational support is available. Plain Docker namespaces alone are not sufficient justification for enabling arbitrary public code execution.

Every job must use:

- A pinned, minimal, read-only image identified by immutable digest; no runtime package installation.
- A non-root UID/GID, no Linux capabilities, `no-new-privileges`, restrictive seccomp and AppArmor/SELinux policy where supported.
- Network namespace with no external network access; no DNS, host networking, metadata endpoint, or outbound proxy.
- No host bind mounts, no Docker socket, no shared writable workspace, no cloud credentials, and no application environment variables.
- Read-only root filesystem and a small per-job tmpfs/work directory with a strict byte/inode quota.
- Hard limits for CPU, memory, process count, file descriptors, wall-clock time, stdout/stderr bytes, and input source size.
- One job per sandbox; destroy the sandbox and writable layer after completion, timeout, cancellation, or worker failure.
- A worker-side watchdog that kills the entire sandbox process tree, not only the direct child.

Initial conservative limits (tune from measured load before launch): source 64 KiB; wall time 5 seconds; memory 128 MiB; CPU quota 0.5 core; PIDs 32; output 64 KiB combined; writable scratch 16 MiB. These are proposal values, not implemented guarantees.

## 4. Job contract and lifecycle

The API creates a random opaque job ID and associates it with the authenticated user in persistent storage. The queue message should contain only the job ID and a short-lived authenticated reference; avoid putting user IDs, bearer tokens, provider credentials, or other secrets in process arguments or logs.

Lifecycle: `queued -> running -> succeeded | failed | timed_out | cancelled`.

- Enforce per-user concurrency, daily execution count, and total runtime quotas before enqueue and again at worker claim.
- Use idempotent job claims with a lease/heartbeat. A worker crash must not cause two workers to execute the same job concurrently.
- Re-check ownership on every status/result/cancel request.
- Apply bounded queue retention and TTLs; expire abandoned jobs and results.
- Treat source code and all output as untrusted data. Escape output in the UI; never interpret it as HTML or tool instructions.
- Return structured status, exit code, bounded stdout/stderr, and duration. Do not return host paths, environment details, internal exceptions, or infrastructure identifiers.
- Keep audit metadata (owner, timestamps, limits, outcome) but do not log source code by default.

## 5. API and worker boundaries

Suggested future module layout:

```text
workspace/execution/
  schemas.py       # strict request, job, and result models
  service.py       # authorization, quotas, enqueue, status, cancellation
  queue.py         # Redis queue adapter; no runtime privileges
  worker.py        # private worker entry point
  runtime.py       # gVisor/Firecracker adapter and hard limits
  cleanup.py       # watchdog, TTL, and orphan cleanup
```

The public API container must not include a privileged runtime client or access to the worker host. The worker must not have the application database password, JWT signing secret, OAuth secrets, SMTP credentials, or provider API keys. Use a narrowly scoped queue identity and short-lived job references.

## 6. Testing and verification gates

Before any production enablement, add automated tests and infrastructure-level verification for:

1. Cross-user job/status/result/cancel access is denied.
2. Network egress, DNS, loopback-to-host, cloud metadata, and private address access are blocked from inside the sandbox.
3. Host files, sibling jobs, runtime sockets, credentials, and environment variables are not visible.
4. CPU, memory, PIDs, disk, file descriptors, wall time, and output limits are enforced and terminate the whole process tree.
5. Malformed jobs, oversized source, queue replay, duplicate delivery, worker crash, lease expiry, and cancellation are handled safely.
6. Sandbox is destroyed after success, exception, timeout, cancellation, and worker restart.
7. Image digest, runtime version, kernel/host configuration, and security profile are pinned and recorded.
8. Penetration testing and a documented operational incident/revocation procedure are complete.

Unit tests with a mocked runtime are necessary but do not prove isolation. Network and host-boundary checks must run on the actual worker infrastructure.

## 7. Rollout stages

- **Stage 0 — current:** keep `ENABLE_TOOLS=false` and code execution unavailable. No user code runs on the API host.
- **Stage 1 — local prototype:** isolated development VM, synthetic data only, no public endpoint or production secrets.
- **Stage 2 — private staging:** private worker network, quotas, audit, watchdog, adversarial tests and independent review.
- **Stage 3 — limited opt-in:** explicit allowlist, low quotas, alerting, kill switch, and documented rollback.
- **Stage 4 — broader availability:** only after measured reliability, abuse monitoring, capacity controls, and security sign-off.

## 8. Deployment constraints

The existing Render Web Service is the public API, not the sandbox worker. Do not enable execution by changing `CODE_EXECUTION_SANDBOX_CONFIRMED` or `ENABLE_TOOLS`. A Render deployment must not be considered isolated merely because it runs in a container. Deploy the worker only on infrastructure that supports the required runtime, private networking, resource enforcement, and host-level controls.

Redis is a queue dependency, not a security boundary by itself. It must be private, authenticated, encrypted in transit where supported, and configured with least-privilege credentials. Queue payloads and results require TTLs and size limits.

## 9. Launch decision checklist

Execution remains **disabled** until all are true:

- [ ] Dedicated worker VM and supported isolation runtime provisioned.
- [ ] No API-to-host runtime socket or privileged access.
- [ ] Network egress and metadata access blocked and tested.
- [ ] Per-job CPU/RAM/PID/time/disk/output limits tested.
- [ ] Tenant authorization, quotas, idempotency, and cancellation tested.
- [ ] Cleanup and crash recovery tested.
- [ ] No secrets exposed to worker or sandbox.
- [ ] Independent security review and operational kill switch approved.
