# 0023 - Effective enabled Stage In/Out capabilities in hello

**Status:** Accepted, 2026-12-17. Amends
[0010](0010-selective-stage-solves-and-live-generators.md).

## Context

`hello.stages[]` derives `has_stage_in` and `has_stage_out` from component
presence. The Stage In/Out components also have an **Enabled** input: a
disabled Stage Out neither converts nor answers a solved request, and a
disabled Stage In should not claim an input mode. Presence-only advertisement
therefore said `has_stage_out: true` for a disabled Stage Out. Blender trusted
the field, kept the stage two-way, and waited for an answer that could never
arrive.

The protocol fields are additive and optional. Older peers may omit them, and
older Grasshopper versions send `has_stage_out: true` from presence alone.

## Decision

- **Derive effective capabilities once in the Grasshopper registry.**
  `StageRegistry` resolves ownership/conflicts and computes `has_stage_in` from
  enabled Stage In claims and `has_stage_out` from enabled Stage Out claims.
  A key remains listed while any component claims it, even when both halves are
  disabled; `enabled` is true when at least one enabled half claims it.
  `StageAnswers` and the one-way Stage In status path use the same effective
  output capability.
- **Republish when capabilities change.** Effective capability sets are part
  of the published-view change test, so toggling either **Enabled** input marks
  the view dirty and republishes `hello` (and reevaluates pending schema
  publication) without requiring a stage-set change.
- **Blender consumes effective presence.** A republished `hello` applies
  `has_stage_in` and `has_stage_out` as before: a `false` Stage Out makes the
  stage one-way (no pending wait, no apply of leftover answers), and a `false`
  Stage In makes it a generator (empty geometry hash, no prefix clone). An
  absent or non-boolean field stays unknown and keeps the saved mode.
- **Additive compatibility, no new capability string.** New Grasshopper sends
  `false` for a disabled Stage In/Out; older Blender readers that know the
  optional fields already treat `false` as generator/one-way. An absent field
  keeps the saved mode. A new Blender cannot distinguish an old sender's
  presence-only `true` from a genuinely enabled Stage Out, so it keeps the
  previous two-way behavior; upgrading Grasshopper is what fixes the disabled
  Stage Out case. No capability negotiation is needed because the wire shape
  and the meaning of every value an old reader already understood are intact.

```mermaid
flowchart LR
    HI["has_stage_in"] -->|"false"| GEN["generator: empty geometry hash,<br/>Params drive the stage"]
    HI -->|"true"| PREFIX["prefix sent to Stage In"]
    HI -->|"absent"| KEEP1["keep saved inbound mode"]

    HO["has_stage_out"] -->|"false"| ONE["one-way: no wait,<br/>no response applied"]
    HO -->|"true"| TWO["two-way: response awaited and applied"]
    HO -->|"absent"| KEEP2["keep saved outbound mode"]

    EN["Enabled input toggled"] --> REP["hello republished with the new effective fields"]
```

## Consequences

- Disabling Stage Out flips `hello` to `has_stage_out: false`; Blender releases
  any wait and treats the stage as one-way. Re-enabling republishes `true` and
  restores the two-way wait.
- Disabling Stage In flips `hello` to `has_stage_in: false`; Blender uses the
  generator request path. Re-enabling restores the prefix path.
- Old Grasshopper senders keep the known limitation (presence-only `true`) on
  a disabled Stage Out; the stage can still be frozen or disabled in Blender
  until the plugin is upgraded.
- No wire version bump, fixture regeneration or `.blend` migration is needed.
