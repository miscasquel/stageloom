# 0025 - Solve batches read an immutable input snapshot

**Status:** Accepted, 2026-12-17. Amends
[0010](0010-selective-stage-solves-and-live-generators.md) and builds on
[0024](0024-ref-refusal-invalidates-held-geometry.md).

## Context

A request solve pinned only the answer `rid` (`StageSlot.SolveRid`). The
accepted request's parameters and held frame stayed live on the slot, so a
newer request arriving while the Grasshopper solve was running could replace
them between components. Components later in the same solve then read the new
request's inputs while Stage Out labelled the answer with the old rid. A
stateful definition could also see half of one request and half of the next in
one solve and advance again for the queued request. The scheduler already kept
one queued solve, but `BeginRequestSolve` did not reject a second delegate while
a batch was active, and `AcceptRequest` still mutated the live inputs.

## Decision

- **Separate accepted state from the solve snapshot.** `StageSlot` keeps the
  accepted request/held geometry (`Rid`, `Params`, `Frame`) and a separate
  immutable `SolveInput` (`rid`, copied params, held frame, status epoch and a
  pinned flag). `RequestStage` freezes the accepted request when it queues a
  request; `BeginRequestSolve` pins that snapshot per requested key for the
  whole batch.
- **Components read only the snapshot.** Stage In reads the frame, attributes,
  rid and epoch from `SolveInput`; Stage Out answers the snapshot's rid; Param
  reads the snapshot's params. A newer request updates the accepted slot and
  pending queue but does not touch the active snapshot. The pinned solve
  survives a newer accepted request so its result still names its own rid;
  Blender drops a superseded answer by rid (§6.4). A user-driven solve reads a
  coherent accepted snapshot and is dropped when the accepted frame or epoch
  moves.
- **One batch at a time, latest wins for the next.** `BeginRequestSolve`
  refuses to start while another batch is active, so a request arriving
  mid-solve can only sit in `PendingRequests` (latest per key overwrites the
  earlier pending one). `SolutionEnd` releases the active snapshot and only
  then schedules the next batch.
- **Late writes and refusals respect the snapshot.** Stage In/Out status writes
  are committed only while the solve's input is still the accepted one, so a
  stale solve cannot reset a newer request's `waiting` state. `RefuseRef` /
  `DropKeyLocked` replace the active snapshot with a cancelled one (empty
  frame and rid, old params) and clear the solver state; a full resend that
  arrives before the old batch ends does not leak into the cancelled solve and
  runs in the next batch. `FinishRequestSolveLocked` clears cancelled snapshots
  as well as active ones.

No wire change is needed: request/response framing and `unknown_ref` recovery
are unchanged.

```mermaid
sequenceDiagram
    autonumber
    participant B as Blender
    participant G as Grasshopper

    B->>G: request R1 (params, geometry)
    G->>G: accept R1, pin immutable snapshot S1 for the solve batch
    B->>G: request R2 arrives mid-solve (newer params or geometry)
    G->>G: accept R2 and queue it, S1 stays pinned for the running batch
    G-->>B: response labelled rid R1 (from snapshot S1)
    B->>B: drop R1 if R2 already superseded it
    G->>G: SolutionEnd releases S1, next batch pins S2 from R2
    G-->>B: response labelled rid R2
```

## Consequences

- Every component in a solve batch sees the same rid, params and held frame;
  a mid-solve request cannot mix inputs or relabel an answer.
- A newer request's frame/params wait for the next batch rather than starting a
  second solve concurrently, so a stateful definition advances once per
  request/frame instead of twice.
- The answer for an in-flight solve can still be emitted after Blender has
  superseded it; it carries the old pinned rid and Blender drops it as stale.
- Refused refs still invalidate held geometry and drop the active solve; the
  full resend recovers in its own batch.
