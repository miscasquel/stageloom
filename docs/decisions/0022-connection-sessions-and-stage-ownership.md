# 0022 - Connection sessions own stage keys and per-session metadata

**Status:** Accepted, 2026-12-16.

## Context

The Blender WebSocket server accepted every connection and broadcast every
queued request to every socket. A single global bridge state held the document
name, capabilities and connection flag, so two Grasshopper documents could both
receive one request, both answers could be applied, and the last `hello` won the
capability state. A late standalone error could also overwrite a stage that had
already settled with a successful answer.

The wire protocol already defined `duplicate_stage`, but neither side used it to
refuse a second connection that claimed an existing stage key. Multiple
simultaneous test clients with distinct keys are useful and valid, so refusing
every second connection would be too broad.

## Decision

- **One connection is one session.** The server assigns a monotonic session id
  per accepted socket; the bridge session registry is the single owner of the
  session's document, capability list, claimed stage keys, acceptance flag and
  timestamp. The server keeps only the session-to-socket transport map.
- **Hello claims are atomic.** A stage key has at most one live owner. A `hello`
  validates every claimed key before changing anything; if a key belongs to
  another live session, the server sends the existing `duplicate_stage` error
  frame naming the key (with the key in `stage`), closes the new connection, and
  leaves the active owner, its document, capabilities and timestamp untouched.
  Closing a session releases only its own claims.
- **Requests route by stage owner.** Outgoing frames derive their target stage
  from their encoded header and are queued only for that stage's owning session;
  an unowned stage returns `False` from `send` so the engine records an
  undelivered/disconnected request instead of waiting for a timeout.
- **Incoming frames carry session identity.** Server frames are tagged with the
  sending session id; the engine drops frames from closed sessions and accepts
  schema/response/error frames for a stage only from its current owner. Direct
  `bridge.post_incoming(header, sections)` calls keep the legacy no-session path
  used by unit tests. Our no-session `_on_client_hello` keeps the legacy
  all-stages reset/global caps behavior.
- **Per-stage engine decisions consult the owning session.** Request connection
  state, capability-driven definition serialization (`blocks/2`), playback
  session supersession and bake wait checks are per owner. With no real session
  registry (direct tests that set `bridge.state`), they fall back to the legacy
  global values. Legacy `bridge.state` fields stay coherent for the UI and
  tests: single-session values match the old behavior; multiple sessions derive
  deterministic joined docs and sorted capability unions.
- **Standalone errors need an outstanding request.** A standalone `error` acts
  only when its `rid` is still pending for that stage. Late matching-rid,
  no-rid and post-success `unknown_ref` errors are diagnostics only and never
  change a settled `ok` stage, clear its applied state, or arm a resend.
  Response-shaped errors keep their existing correlation rules.

```mermaid
flowchart LR
    subgraph Clients["Grasshopper connections"]
        A["Document A"]
        B["Document B"]
        C["Document C"]
    end

    subgraph Server["Blender server: one session per accepted socket"]
        SA["session 1<br/>owner of stage.000, stage.001<br/>close releases these claims only"]
        SB["session 2<br/>owner of stage.002"]
        REF["refused hello"]
    end

    A -->|"hello: stage.000, stage.001"| SA
    B -->|"hello: stage.002"| SB
    C -->|"hello: stage.001"| REF
    REF -->|"duplicate_stage, connection closed"| C
    SA -->|"requests for stage.000/001"| A
    SB -->|"requests for stage.002"| B
```

## Consequences

- Two clients with distinct stage keys run simultaneously and receive only their
  own requests; one client's answers, schemas and capabilities cannot affect the
  other's stages.
- Two clients claiming one key: the first keeps working and the second is
  refused with `duplicate_stage`; after the first disconnects, the key becomes
  unowned and another connection can claim it cleanly.
- Closed-session frames already queued are dropped, so a late response cannot
  apply to a new session that reuses the stage key.
- The wire format is unchanged (protocol v1, no new error codes); the C#
  `ProtocolHandler` already surfaces error frames on the named stage. See
  `blender/tests/headless/test_client_sessions.py` for the session isolation,
  duplicate refusal, close/reconnect fencing and late-error regressions.
