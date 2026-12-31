# 0026 - Topological gate order and bake-scoped failures

**Status:** Accepted, 2026-12-17. Amends
[0009](0009-playback-sync-and-native-stage-bake.md),
[0014](0014-bake-freezes-upstream.md) and
[0015](0015-bake-triggers-downstream.md) for cross-object ordering and bake
failure scope.

## Context

Within one stack, stages follow modifier order, but the per-frame gate walked
scene stacks in object index order. A consumer object created before its source
could therefore read the source's previous-frame output during Play Every Frame
or a native bake. The bake's freeze set and dependent trigger already used the
dependency walk, but the per-frame gate visited every stack in the scene and
the operator rolled a completed bake back when *any* scene stage failed. An
unrelated disconnected or unbound two-way stage incremented the global failure
count and deleted a successful bake.

## Decision

- **One dependency order source.** `engine/dependencies.py` owns
  `topological_stage_order`, which orders `(object, stage)` pairs upstream
  before downstream using the existing `stage_dependencies` graph, with the
  caller's sequence as the deterministic tie-break and cycle fallback. It also
  owns `stage_closure` (the selected stage's upstream list plus ordered
  downstream dependents) and the shared graph/order helpers behind
  `stage_dependents`.
- **Gate order is topological across objects.** The per-frame gate prepares
  every scene stack, orders all live stages with `topological_stage_order`, and
  visits them in that order while each stack keeps modifier order. Prefix
  batching is reset when the order returns to an object after another object.
  Every scene stage is still visited and diagnosed during Play Every Frame.
- **Bake failure scope is its dependency closure.** The bake operator computes
  `stage_closure(obj, stage)` once and passes the selected stage, upstream
  inputs and downstream dependents as an explicit scope to the gate. Only gate
  failures inside that scope are counted against the bake and trigger rollback;
  a failure outside it still appears in the trace and global playback
  diagnostics but cannot roll back completed native data. A closure failure
  still rolls the bake back as before.

```mermaid
flowchart LR
    subgraph ObjA["Object A stack"]
        A1["stage A1<br/>upstream input"] --> A2["stage A2<br/>selected for bake"]
    end
    subgraph ObjB["Object B stack"]
        B1["stage B1<br/>downstream, asked once"] --> B2["stage B2<br/>downstream, asked once"]
    end
    A2 -->|"cross-object prefix read<br/>Object Info / Collection Info"| B1
    X["stage on Object C<br/>failure outside the closure"] -. "diagnostic only" .-> A2
```

The per-frame gate visits `A1 → A2 → B1 → B2` in that dependency order. A
failure on any closure stage rolls the bake back; `X` cannot.

## Consequences

- Play Every Frame, a native bake and the post-bake dependent trigger all read
  the same dependency graph, so cross-object ordering cannot drift between the
  playback path and bake bookkeeping.
- The gate visits all scene stages even during a bake, preserving live
  diagnostics and normal scene consistency; only the rollback/readiness budget
  is scoped to the bake closure.
- No protocol, bake format or stage-property change. The unchanged failure
  counters remain scene-wide diagnostics, with the bake scope failures tracked
  separately for the operator.
- Headless coverage: `test_chain_playback.py::CrossObjectChainPlaybackTests`,
  `test_chain_bake.py::DependencyTests.test_20_cross_object_dependency_order_is_topological`
  and `BakeFreezeTests.test_17`–`test_19`.
