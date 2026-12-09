# Sandbox Job Protocol

Status: **Protocol design only — not implemented; arbitrary code execution remains disabled.**

This document specifies the API/worker control-plane contract for a future isolated execution service. It does not provision infrastructure, add a queue, execute source code, or authorize enabling any execution feature flag. The current runner remains validation-only.

Related: [Isolated Code Sandbox Architecture](CODE_SANDBOX_ARCHITECTURE.md).

## 1. Trust boundaries and responsibilities

| Component | May do | Must not do |
|---|---|---|
| Public API | Authenticate the user, enforce ownership and quotas, validate requests, persist job metadata/source, enqueue an opaque reference, serve status/results | Start a process, mount a runtime socket, execute source, expose worker credentials |
| Queue | Deliver bounded opaque job references with at-least-once semantics | Be the source of truth for ownership or job state |
| Worker control plane | Authenticate API messages, claim/lease jobs, validate payload integrity and limits, request an isolated runtime | Trust queue contents, accept user bearer tokens, access the application database |
| Per-job runtime | Eventually execute one job under the approved isolation profile | Access the API host, sibling jobs, secrets, network egress, or persistent host storage |
| Result collector | Validate worker identity and result envelope, enforce output limits, persist a terminal result | Trust arbitrary worker output or accept stale lease results |

The API database is authoritative for ownership and lifecycle state. The queue is a delivery mechanism only. A worker must never infer a user's identity or authorization from a queue message.

## 2. API request and idempotency

A future authenticated submission endpoint should accept only a strict, versioned request model:

- `protocol_version`: supported integer version.
- `language`: allow-listed language identifier (initially `python` only).
- `source`: UTF-8 text, bounded by the configured source limit.
- `idempotency_key`: client-generated random value with a strict length and character limit.
- Optional execution profile: selected from a server-side allow-list; clients cannot supply raw runtime flags, image names, mounts, environment variables, or resource values.

The API must derive the owner exclusively from the authenticated principal. It must not accept `user_id`, `session_id`, role, quota, or ownership fields from the request body.

Idempotency is scoped to the authenticated owner and endpoint. Persist a unique constraint over (owner, idempotency key, operation). Repeating the same key with the same normalized request returns the original job; reusing it with a different request returns a conflict. Store a cryptographic request fingerprint, not a raw source copy in logs. Apply per-user and global admission limits before enqueue.

The API generates an unpredictable opaque job ID (UUIDv4 or equivalent). Job IDs are identifiers, not authorization tokens.

## 3. Persisted job record

The API's durable record should contain at least:

- opaque `job_id` (primary key);
- authenticated `owner_user_id` (foreign key, API-only);
- protocol version and allow-listed language/profile;
- source storage reference, byte length, and SHA-256 digest;
- idempotency-key digest and normalized request fingerprint;
- state, creation/update timestamps, expiry timestamp;
- attempt count, lease generation, lease expiry, and worker identity;
- cancellation-request timestamp;
- terminal status, exit code, bounded output references/lengths, and duration.

Source and results must be encrypted at rest where supported, access-controlled, size-bounded, and deleted according to a documented retention policy. Do not store source or output in application logs, queue metadata, metrics labels, or exception messages. A database migration is required before implementing this record; do not assume `create_all` is a substitute for production schema migration discipline.

## 4. Queue message: reference, not authority

The queue message should be small and contain no user identity, source text, bearer token, provider secret, or database credential. Proposed shape:

```json
{
  "protocol_version": 1,
  "job_id": "opaque-random-id",
  "payload_sha256": "hex-digest",
  "capability": {
    "key_id": "worker-key-version",
    "issued_at": 1800000000,
    "expires_at": 1800000060,
    "nonce": "base64url-encoded-32-random-bytes",
    "audience": "sandbox-worker",
    "permissions": ["claim", "read_payload", "write_result"],
    "signature": "base64url-hmac"
  }
}
```

This is a design example, not an implemented schema. Capability timestamps are integer Unix seconds in UTC; booleans, strings, and fractional values are invalid. The nonce is 32 cryptographically random bytes encoded as unpadded base64url (43 characters). The HMAC-SHA256 signature is also unpadded base64url (43 characters). The current standalone verifier in `sandbox/runner/protocol.py` validates this envelope shape, but is not connected to API, queue, or worker traffic. The capability is a short-lived, narrowly scoped proof that the API authorized this exact job reference. It must be signed over a deterministic canonical representation including the protocol version, job ID, payload digest, audience, permissions, timestamps, nonce, and key ID. Use constant-time signature comparison, strict parsing, key rotation, and a small maximum clock skew.

A capability must be bound to one job, one audience, one payload digest, and a short validity window. It must not grant access to other jobs or permit arbitrary API operations. The worker must atomically consume the nonce/claim so replay cannot create a second active execution. If the capability expires before claim, the API may issue a new one after checking the job is still queued and unexpired.

Prefer the worker fetching the payload over a private authenticated channel after claim. The worker verifies the received byte length and SHA-256 against the signed metadata before parsing. Do not place source code in Redis queue entries or process command-line arguments.

## 5. Claim, lease, retries, and fencing

Queue delivery is assumed to be at-least-once. Duplicate delivery is normal and must not cause concurrent execution.

1. Worker authenticates using a dedicated service identity (prefer mTLS plus a narrowly scoped credential).
2. Worker submits the opaque job ID and capability to the private claim endpoint.
3. API atomically transitions `queued -> running`, increments a monotonically increasing lease generation, and records a short lease expiry and worker identity.
4. A second worker cannot claim a job with an active lease. It receives an explicit already-claimed/expired response, not the source payload.
5. Worker heartbeats extend the lease only when the job ID, worker identity, and lease generation all match.
6. Every result or state update includes the lease generation. The API rejects stale generations, expired leases, and updates from a different worker.
7. If a worker disappears, the lease expires. A bounded recovery process may requeue only retryable jobs after confirming the previous runtime is destroyed or fenced off.

A lease alone is not proof that an old worker stopped. Before retrying, the control plane must ensure the previous runtime cannot continue executing (for example, through host-level worker fencing and confirmed sandbox teardown). Never allow two live runtimes for one job.

Retries are bounded and only for explicitly retryable infrastructure failures. User-code failures, timeouts, policy rejections, and cancellation are terminal. Preserve an audit trail of attempts without storing source or secrets.

## 6. State machine and cancellation

Allowed public states:

- `queued`
- `running`
- `succeeded`
- `failed`
- `timed_out`
- `cancel_requested`
- `cancelled`
- `expired`

Allowed transitions:

```text
queued -> running | cancelled | expired
running -> succeeded | failed | timed_out | cancel_requested
cancel_requested -> cancelled | succeeded | failed | timed_out
```

The API owns state transitions. A worker may submit a proposed outcome, but the API validates it against the current state and lease. Terminal states are immutable except for separately recorded administrative annotations.

Cancellation is an authenticated owner action. The API records the request and sends a control message to the worker. The worker must terminate the complete sandbox process tree, verify teardown, then acknowledge cancellation. If completion wins the race, the API records the actual terminal outcome; it must not report `cancelled` unless teardown is confirmed. A timeout watchdog must work even if the worker stops heartbeating.

## 7. Result envelope and output handling

A worker result should include:

- protocol version, job ID, attempt/lease generation;
- terminal outcome from a strict enum;
- integer exit code where applicable;
- stdout and stderr as bounded byte payloads or references;
- total output byte count and execution duration;
- source digest and runtime image digest;
- worker identity and result timestamp.

The API validates the envelope, worker identity, lease generation, source digest, result size, and state transition before accepting it. The worker must enforce the combined output cap while collecting output; truncating only after unbounded buffering is not safe.

Treat stdout/stderr as hostile text. Escape it in the frontend; never render it as HTML, Markdown with active content, or executable instructions. Do not return host paths, environment variables, internal exception traces, infrastructure addresses, or runtime control details.

## 8. Authentication, transport, and secrets

- Keep worker endpoints on a private network; do not expose them through the public API router.
- Authenticate service-to-service traffic with mTLS or an equivalent rotated workload identity. HMAC capabilities provide job-scoped authorization, not transport encryption or worker identity by themselves.
- Keep signing keys in a secret manager or protected runtime configuration; support key IDs and rotation with bounded overlap.
- Worker credentials must be scoped to claim/read-payload/write-result for assigned jobs only.
- Worker must not receive application DB credentials, JWT signing secrets, OAuth credentials, SMTP credentials, user access tokens, or provider API keys.
- Never put credentials in job payloads, environment inherited by the sandbox, command arguments, logs, or result envelopes.
- Apply request size limits, strict JSON parsing, content-type checks, timeouts, rate limits, and audit logging to every private endpoint.

## 9. Required protocol tests

Before connecting a queue or runtime, add tests for:

1. Unknown protocol versions, extra fields, missing fields, wrong types, oversized payloads, invalid UTF-8, and digest mismatch are rejected.
2. A capability with a modified job ID, digest, audience, permission, timestamp, nonce, or signature is rejected.
3. Expired capabilities, replayed nonces, key rotation, and clock-skew boundaries behave as specified.
4. Idempotent same-request retry returns one job; conflicting reuse returns a conflict.
5. Duplicate queue delivery cannot create concurrent claims.
6. Lease expiry, heartbeat, worker restart, stale generation, and fencing prevent double execution.
7. Cross-user status/result/cancel requests are denied even when a job ID is known.
8. Cancellation/timeout races cannot produce false terminal states.
9. Oversized output is stopped at collection time; hostile output is safely escaped in the UI.
10. Worker authentication failures and malformed result envelopes fail closed.

Unit tests and mocked workers verify protocol logic only. They do not prove mTLS configuration, network isolation, host fencing, or sandbox isolation. Those require integration tests on the actual worker infrastructure and independent security review.

## 10. Implementation gates

Do not implement queue wiring or turn on code execution until all of the following are separately reviewed:

- Persistent job schema and migration strategy approved.
- Private queue and worker network provisioned with TLS/authentication and least privilege.
- Worker identity, capability signing, key rotation, and revocation procedures implemented.
- Lease/fencing and crash recovery proven under adversarial integration tests.
- Dedicated worker VM and approved gVisor/Firecracker runtime meet the isolation architecture.
- No egress, host mounts, runtime sockets, metadata access, or application secrets are reachable from a sandbox.
- CPU, memory, PID, disk, wall-time, file-descriptor, and output limits are enforced by the runtime.
- Cleanup, retention, quotas, abuse monitoring, kill switch, and incident response are operational.
- Independent security review and staging verification are complete.

Until then, the current validation-only runner must continue returning `execution_disabled` for valid requests.
