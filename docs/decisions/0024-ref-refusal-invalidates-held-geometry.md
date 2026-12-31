# 0024 - A refused ref invalidates held geometry until full

**Status:** Accepted, 2026-12-17.

## Context

A `ref` request carries no geometry: it names a hash of geometry Grasshopper
already holds for that stage. Grasshopper read `geom.mode` but committed the
new `rid` and params, and waited until after that to test whether the held
frame could serve the ref. When the ref was refused, it kept the old frame,
sent `unknown_ref`, and left the refused `rid` in the slot. A later user or
dependent Stage Out solve could therefore answer the old geometry under the
refused `rid`.

Request state and held geometry have different lifetimes. The accepted request
(`rid`, params, statuses) must not change until the request is validated, and
a geometry miss must stop the old frame from being presented as an answer
while Blender is resending in full.

## Decision

- **Validate before mutating accepted state.** `ProtocolHandler` checks a ref
  against the held frame and invalidation state before calling
  `StageSlot.AcceptRequest`. A full request or a servable ref commits the
  request snapshot and its frame together; a refused ref never becomes the
  accepted `rid`/params.
- **Keep history, invalidate geometry.** `StageSlot.RefuseRef` leaves the
  previous accepted `rid`/params untouched as history, replaces `Frame` with
  `HeldFrame.Empty`, marks the slot `GeometryInvalid`, clears any pinned solve
  and records `unknown_ref`. The handler drops pending and active solves for
  that key and still sends the `unknown_ref` error frame for the refused rid,
  so Blender resends full.
- **Close every answer path until full.** `AnswerRid` is empty while invalid,
  `ShouldAnswer`/`IsRequestDriven` refuse the key, `RequestStage` queues no
  solve, and `RetryStaleSolves` skips it. Stage Out holds the `unknown_ref`
  status and emits no response instead of falling into its idle branch. Stage
  In emits no old geometry or rid while the frame is empty, and drops a build
  whose frame was invalidated or replaced while it ran.
- **Full restores answerability.** A full request (including Blender's resend
  with the refused rid) commits a new frame, clears `GeometryInvalid`, resets
  the statuses to `waiting`, and schedules the normal request solve.

No wire change is needed: `unknown_ref` and Blender's full resend already
define the recovery.

```mermaid
stateDiagram-v2
    [*] --> Valid: full request commits rid, params and frame
    Valid --> Valid: full request or servable ref commits a new request
    Valid --> Invalid: ref refused; old rid kept as history,<br/>frame emptied, GeometryInvalid set, solves dropped,<br/>unknown_ref sent
    Invalid --> Invalid: ref or dependent solve arrives;<br/>no solve, no answer
    Invalid --> Valid: full request arrives and commits a frame
```

## Consequences

- A refused ref cannot leak stale geometry under the refused rid or the old
  accepted rid; user, dependent and forced solves stay quiet with `unknown_ref`
  visible until a full request arrives.
- Only the affected stage key is invalidated; sibling keys and connection
  sessions keep their state.
- The slot now has an explicit distinction between its last accepted request
  and whether that request's held geometry is answerable, as the first step
  toward separating held geometry from request bookkeeping.
