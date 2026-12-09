# FreeLLMAPI gateway integration

Apeiron connects to FreeLLMAPI as a separately hosted OpenAI-compatible inference
gateway. The FreeLLMAPI application itself is not copied into the Apeiron
runtime and no upstream free-provider capacity is assumed to be guaranteed.

## Connect it

1. Deploy or run FreeLLMAPI separately and configure its own provider credentials,
   routing policy, and gateway authentication.
2. Expose the gateway through a trusted public HTTPS endpoint. Do not expose an
   unauthenticated gateway to the public internet.
3. In Apeiron, open Settings → AI providers and select **FreeLLMAPI Gateway**.
4. Enter the gateway API key configured for that FreeLLMAPI instance.
5. Enter its OpenAI-compatible API base URL, ending in `/v1`, then save.
6. Load the model catalog and test a model before assigning the connection to an agent.

## What Apeiron supports through this connection

The initial integration uses Apeiron's existing OpenAI-compatible adapter:
- Chat Completions requests.
- Server-sent-event text streaming.
- `/models` model discovery when the gateway exposes it.
- Existing per-user encrypted credential storage and connection ownership checks.

FreeLLMAPI capabilities outside the common Chat Completions contract (for
example image/audio/video generation, embeddings, provider-specific analytics,
or multi-model fusion controls) are not exposed by this initial adapter. They
need dedicated Apeiron APIs and contract tests before being advertised as
available. The gateway's own provider quotas, availability, and terms continue
to apply.

## Security boundaries

- Each connection belongs to the authenticated Apeiron user who created it.
- The API key is encrypted at rest; it is never returned to the browser after
  creation and is not stored in browser storage.
- Custom gateway URLs must be public HTTPS endpoints. Local, private, loopback,
  and link-local targets are rejected to reduce SSRF risk.
- DNS validation alone cannot eliminate DNS rebinding. Production deployments
  must also enforce outbound network/egress restrictions.
- Use a dedicated gateway key with the smallest practical permissions and
  rotate it if exposed.
- Do not place FreeLLMAPI or upstream provider secrets in frontend code,
  source control, prompts, or logs.

## Operational note

FreeLLMAPI is a separate service. Apeiron does not deploy it, operate its
provider pool, or promise free model availability. Treat upstream free tiers
as best-effort and configure explicit fallback/limits in the gateway itself.
