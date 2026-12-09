# Sandbox worker contract prototype

**This is not a code-execution sandbox.** The worker validates a JSON envelope
and always returns `execution_disabled` for otherwise valid jobs. It never
runs submitted source. Do not connect it to production traffic or describe it
as an execution service.

## Local contract smoke test

Build from the repository root:

```sh
docker build -t apeiron-sandbox-contract:dev -f sandbox/runner/Dockerfile sandbox/runner
printf '%s' '{"job_id":"demo-1","language":"python","source":"print(1 + 1)"}' \
  | docker run --rm -i --network none --read-only --cap-drop ALL \
      --security-opt no-new-privileges --pids-limit 32 --memory 128m \
      --cpus 0.5 --tmpfs /tmp:rw,noexec,nosuid,size=16m \
      apeiron-sandbox-contract:dev
```

Expected result: `{"status":"unavailable","error":"execution_disabled","job_id":"demo-1"}`.

The Docker flags above are useful defense-in-depth for this inert contract
smoke test; they do not by themselves establish a production-grade isolation
boundary. A future execution implementation requires a dedicated worker VM,
gVisor or Firecracker, enforced network isolation, resource controls, cleanup,
and independent adversarial verification as specified in
[../../docs/CODE_SANDBOX_ARCHITECTURE.md](../../docs/CODE_SANDBOX_ARCHITECTURE.md).

## Input contract

The JSON object must contain exactly:

- `job_id`: non-empty string, at most 128 characters.
- `language`: currently only `python`.
- `source`: string, at most 64 KiB in UTF-8.

The complete JSON request is capped at 128 KiB. Source is never echoed or
logged. The process has no queue client, API credentials, database access, or
runtime socket.
