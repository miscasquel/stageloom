# Known issues

**Status:** 0.9.1, verified 2026-12-29.
The original audit was against HEAD `18d22c2` on 2026-12-16; every product
issue in that list is fixed with regression coverage recorded below and shipped
in 0.8.2. 0.9.1 is a correctness patch on the 0.9.0 release candidate; the
remaining entries are deliberate scope limits, environment-only verification
limits and a local build-artifact note, not open code defects.

This file lists known defects, reliability limits, and explicit scope
limitations. It is not the roadmap; planned work is in [docs/plan.md](docs/plan.md).
Severity means:

- **High** — data loss, wrong output, a stalled link, or a possible crash.
- **Medium** — degraded behaviour or a required workaround.
- **Low** — diagnostics or edge-case behaviour.
- **Limitation** — deliberate scope; not expected to be fixed before 1.0.
- **Tooling** — development, test, or release tooling only.

If you hit one of these, include the Stageloom version, Blender version,
Rhino/Grasshopper version, stage state, and the relevant log lines in the issue.

---

## Open product issues

None currently.

---

## Deliberate limitations

These are scope decisions, not regressions. See [docs/plan.md](docs/plan.md) and
[README.md](README.md) for the full list.

- Breps and surfaces are meshed on the way to Blender and are lossy; Blender
  surface objects cannot hold a stage.
- There is no custom frame cache. Freeze and native **Bake stage** are the offline
  path.
- **Clear Bake** permanently deletes the native bake and cannot be undone.
- There is no separate Preview operator; the modifier's viewport/render toggles
  are the preview switch.
- **The active CORNER colour attribute is folded to per-vertex colours.** The
  native wire `mesh.colors` channel is per-vertex u8 sRGB, so a CORNER active
  colour attribute is folded with the last loop for each vertex winning, and
  writing `mesh.colors` creates a POINT `Col` attribute. Preserving per-corner
  variation natively would require a wire/protocol channel expansion. Keep the
  native active channel for per-vertex colour and store per-corner variation in
  a separate named generic CORNER colour attribute (§5.1), which travels with
  its domain and per-corner values intact. See [docs/protocol.md](docs/protocol.md)
  §5 and §5.1,
  `test_geometry_io_edges.py::test_corner_colour_folds_to_one_value_per_vertex`
  and
  `test_attributes.py::test_generic_corner_colour_keeps_variation_while_active_native_folds`.
- Multiple Grasshopper documents answering one stage name are out of scope; a
  conflicting `hello` is refused with `duplicate_stage` and the existing owner
  is left untouched. Distinct stage names are isolated by connection session.
- A stage name is also its Grasshopper key. Renaming a stage rekeys its Blender
  data immediately, but Grasshopper components keep the old text until the
  matching Key input is updated; an answer arriving under the old name is
  ignored.
- Returning curve attributes to Blender is out of scope because the legacy
  Curve helper cannot store them.
- SubD semi-sharp and vertex creases are not carried.
- Grasshopper 2 and Rhino on macOS are not supported through 1.0.
- Upgrading to 0.9.x requires upgrading the Blender add-on and the Grasshopper
  plugin together. 0.9.0 renumbered the pre-launch wire header from draft `v: 2`
  to `v: 1`; 0.8.x peers are refused with `proto_mismatch`, and no shim is
  carried (ADR 0029). 0.9.1 keeps protocol v1 unchanged; 0.9.0 and 0.9.1 peers
  connect with the handshake's version warning.
- Native Windows/Rhino acceptance is recorded informally, not as a formal
  parity matrix. 0.9.1 is the current patch release on the 0.9.0 release
  candidate published for native Windows/Rhino testing; until that matrix is
  recorded the formal acceptance remains Linux/wine. Native Rhino
  geometry/instance checks still skip under Wine.
- C# 5/Mono and the hand-written WebSocket/JSON transport remain through 1.0.

---

## Environment-only verification notes

These are environment or artifact limits, not open code fixes:

- **Native Rhino geometry and instance checks skip under Wine.** The local C#
  suites print explicit `SKIP native ...` lines; all managed/core suites run.
- **C# and `.gha` reproducibility are local-only.** CI has no Wine/Rhino 9
  managed assemblies, so those checks run from `scripts/test-gha` and
  `scripts/test-reproducible-gha` on a prepared machine.
- **`dist/` is a local build artifact.** It is ignored by Git; the current
  `stageloom-0.9.1.zip` is rebuilt from this tree and is the published v0.9.1
  release asset once the release is cut.

---

## Fixed issues

The Blender-floor CI gap formerly listed under Tooling is fixed: the quality
gate is a 5.3.0 + 5.2.0 matrix, matching the add-on's declared
`blender_version_min = "5.2.0"` floor. Blender 5.2.0 passes the full 566-test
headless suite and extension round trip locally as well.

The default test port isolation issue formerly listed under Tooling is fixed
in the current tree: the headless runner and offline gate each pick a free
loopback port and export `STAGELOOM_TEST_PORT`; add-on preference registration
applies that test-only port only to an unmodified production default, while
saved non-default preferences, later preference changes and production (no
variable) keep their normal behavior. Concurrent headless runs no longer
collide on `59130` or a fixed offline port. See
`blender/tests/headless/test_registration.py` and
`blender/tests/offline/run.py`.

The weak baseline-validation issue formerly listed under Tooling is fixed in the
working tree: `benchmarks/baseline.py build` now requires exactly three reports
with matching per-run sample counts and records provenance for all three runs;
validation rejects one-run or non-three-run baselines, missing run provenance,
missing gated or ungated metrics, unknown/duplicate metric keys (duplicate JSON
keys are rejected on load), non-finite or non-positive stored values, and
stored p50/p95/per-run statistics or optional min/max/mean/median fields that do
not match the samples under the shared type-7 percentile definition. The
2026-12-31 stored reference baseline validates; the older 2026-11-16
historical file is rejected as a legacy median-run baseline. Focused coverage is
in `blender/tests/core/test_bench_baseline.py`, and
`scripts/test-bench-baseline` now builds its synthetic baseline from three runs
and mutates samples consistently.

The silent C# fixture-runner pass issue formerly listed under Tooling is fixed
in the current tree: fixture directories missing `frame.bin` or `expect.json`
now report a counted failure and are included in the fixture total, and
typed-accessor checks run before `Report()` so their failures count toward the
exit code. `scripts/test-gha-fixtures` proves both negative paths against a
temporary fixture root without adding bad fixtures to `protocol/fixtures`. See
`grasshopper/tests/console/Program.cs` and `scripts/test-gha`.

The generic `FLOAT_COLOR` colour-space ambiguity formerly listed as Low issue is
resolved in the current tree: generic §5.1 attributes carry raw typed numeric
values with no implicit colour-space conversion (`FLOAT_COLOR` keeps Blender's
raw `color` channels and Grasshopper's direct 0–1 `GH_Colour` mapping, so 0.5
round-trips as 0.5), while the native `mesh.colors` / `pts.colors` channels
remain explicitly sRGB u8 and keep their scene-linear conversion. See
[docs/protocol.md](docs/protocol.md) §5.1,
[ADR 0028](docs/decisions/0028-generic-attributes-carry-raw-numeric-values.md),
`blender/tests/headless/test_attributes.py`,
`grasshopper/tests/console/AttrTests.cs` and
`grasshopper/tests/console/ComponentTests.cs`.

The leading-zero definition namespace issue formerly listed as Low issue is
fixed in the current tree: `idef.` definition and part indices now use one
canonical decimal grammar (ASCII digits, no leading zero except `0`, signed
32-bit range) across Blender's validation/apply parser and the hashing
helpers. Non-canonical tokens such as `idef.00.*` or `idef.0.01.*` are rejected
as `bad_frame` before any mutation instead of being accepted or normalized, and
the hash order preserves distinct non-canonical names instead of collapsing
them onto a canonical key. C# already rejected non-canonical tokens when
planning instances and its hash order now matches. See
[docs/protocol.md](docs/protocol.md) §5.2 and §6.1,
`blender/tests/core/test_validation.py`, `blender/tests/core/test_core.py` and
`blender/tests/headless/test_semantic_validation.py`.

The response-application atomicity issue formerly listed as Medium issue #14
is fixed in the current tree: every response is fully planned and validated
before any Blender data is touched, and the commit phase runs under a stage
snapshot. A failing geometry, colour, crease, curve, point, attribute,
definition, instance-row or node-group writer restores the previously visible
helpers, definitions (including definitions and clouds removed earlier in the
apply), row clouds and node group, without advancing `applied_out_hash`,
`applied_topology` or the settled stage state. Same-topology mesh writes use a
fast channel snapshot instead of copying topology, so the repeat-apply path
stays within its performance budget. See [docs/protocol.md](docs/protocol.md)
§5 and §6.4, [ADR 0027](docs/decisions/0027-atomic-response-apply.md) and
`blender/tests/headless/test_apply_rollback.py`.

The weaker Blender semantic validation issue formerly listed as Medium issue
#13 is fixed in the current tree: one shared validator at the response/apply
boundary checks every protocol geometry group's dtype, shape, count and
completeness before any Blender mutation, rejects NumPy-coerced dtype
mismatches, validates attribute descriptors strictly (components/count/section/
offsets/definition; malformed fields are noted and skipped like C#, malformed
targets are a classified `bad_frame`), and makes instance row pairs
all-or-nothing without truncation. Shared valid/malformed vectors in
`protocol/validation-cases.json` run in both the Python and C# suites. See
[docs/protocol.md](docs/protocol.md) §5 and
`blender/tests/headless/test_semantic_validation.py`.

Recent releases have fixed the Clear Bake deleted-stack crash, whole-object
deletion session-state leak, runtime duplicate-key splitting, stale-answer
application, bake-token release, and the large instance/crease write path.

The cross-object Bake/playback ordering issue formerly listed as Medium issue
#11 is fixed in the current tree: one topological stage order in
`engine/dependencies.py` drives the per-frame gate across objects (upstream
before downstream, modifier order within a stack), and a bake scopes its gate
readiness and failures to the selected stage's dependency closure (upstream
inputs and downstream dependents). An unrelated broken two-way stage stays a
diagnostic and cannot roll back a completed native bake, while a closure-stage
failure still rolls back. See
[ADR 0026](docs/decisions/0026-topological-gate-and-bake-scope.md).
`CrossObjectChainPlaybackTests` in `test_chain_playback.py`,
`DependencyTests.test_20_cross_object_dependency_order_is_topological`,
`BakeFreezeTests.test_17`–`test_19` in `test_chain_bake.py` cover the ordering,
unrelated-failure and closure-failure cases.

The Play Every Frame same-frame skip formerly listed as Medium issue #10 is
fixed in the current tree: every delivered request records an explicit wait
identity (`rid`, object frame and client-session token) with its pending entry,
and the playback gate adopts and awaits that request when it is the same
session/frame/inputs request instead of forgetting it and treating the frame as
unchanged. A previous frame, another session or changed inputs supersede the
stale pending request; abandoning a wait (supersede, timeout, disconnect or a
failed answer) clears its saved rid and advances the nonce so a late answer
cannot match a later request, even when the next frame asks for the same inputs.
`OutstandingFrameWaitTests` in `blender/tests/headless/test_playback_sync.py`
covers the same-frame wait, stale previous-frame supersession with a dropped
late answer, and bounded timeout/disconnect fencing.

The mid-solve input replacement issue formerly listed as Medium issue #4 is
fixed in the current tree: `RequestScheduler` snapshots each requested key's
immutable solve input (`rid`, params and held frame) when a batch starts, and
Stage In, Stage Out and Param read only that snapshot for the whole solve. A
newer request updates the slot's accepted state and queues at most the next
batch (latest per key wins) without changing the in-flight solve's inputs or
starting a second solve before `SolutionEnd`; answers carry the pinned rid and
late status writes are dropped. A refused ref still cancels the active solve
and keeps its held geometry invalid until the full resend runs in the next
batch. See [docs/protocol.md](docs/protocol.md) §4.3, §4.4 and §7 and
[ADR 0025](docs/decisions/0025-solve-input-snapshots.md).

The refused-ref stale-answer issue formerly listed as Medium issue #7 is fixed
in the current tree: a request is validated before it replaces accepted state.
A refused `ref` keeps only the last accepted `rid`/params, invalidates the held
geometry, drops pending/active solves and blocks Stage In/Out answers until a
full request arrives, while preserving the `unknown_ref` reply so Blender
resends in full; the resend clears the invalidation and restores answers. See
[docs/protocol.md](docs/protocol.md) §4.3 and
[ADR 0024](docs/decisions/0024-ref-refusal-invalidates-held-geometry.md).

The disabled Stage Out advertisement formerly listed as Medium issue #5 is
fixed in the current tree: Grasshopper derives `has_stage_in` and
`has_stage_out` from enabled Stage In/Out components, republishes `hello` when
**Enabled** changes, and Blender treats a disabled Stage Out as one-way (no
wait and no apply) and a disabled Stage In as a generator. Old Grasshopper
senders that still report presence-only `true` keep the saved two-way
behavior until the plugin is upgraded. See
[docs/protocol.md](docs/protocol.md) §4.1 and
[ADR 0023](docs/decisions/0023-effective-stage-capabilities.md).

The non-finite Param bounds issue formerly listed as High issue #1 is fixed in
the working tree: every published declaration is normalised at the ingress
(non-finite Min/Max become null and a non-finite Step falls back to 0.1, with
a Param component warning), hello/schema publication commits its markers only
after the frame encodes, and an unexpected failure in the sender tick is
reported in LinkNotes without killing the sender thread. See
[docs/protocol.md](docs/protocol.md) §4.2.

The loaded-duplicate conflict formerly listed as High issue #2 is fixed in the
working tree: resolving one claimant now cleans only its fresh new-key
namespace and never deletes plumbing another live claimant still owns. A
surviving stage keeps its helpers, definitions, clouds and node group intact,
including a frozen survivor whose displayed output must remain. See
[CHANGELOG.md](CHANGELOG.md).

The multi-client isolation issue formerly listed as High issue #3 is fixed in
the working tree: each accepted socket is a connection session with its own
document, capabilities and claimed stage keys. Requests route only to the
owning session, conflicting `hello` claims are refused with `duplicate_stage`
without touching the active owner, closed-session frames are dropped, and a
late standalone error no longer overwrites a settled applied stage. See
[ADR 0022](docs/decisions/0022-connection-sessions-and-stage-ownership.md).

The all-zero point radii issue formerly listed as Medium issue #15 is fixed in
the working tree: current Blender and Grasshopper senders emit `pts.radii` for
every non-empty point cloud, including all-zero radii, and the Grasshopper
sender states its default `0.01` explicitly because Rhino's point cloud has no
radius channel. Blender still resets absent radii to `0.01` on receive for
legacy peers. See [docs/protocol.md](docs/protocol.md) §5.

The native point-cloud colour loss formerly listed as Medium issue #8 is fixed
in the current tree: Grasshopper Stage Out now emits a point cloud's native
colours as `pts.colors` on base geometry and block definitions instead of
flattening it to bare points, generic `pts` attributes still travel through
`attr.*`, and the native colour is not duplicated as a generic attribute. See
[docs/protocol.md](docs/protocol.md) §5.

The large-float attribute memo issue formerly listed as Medium issue #16 is
fixed in the current tree: generic `f32` attribute payloads now have one
canonical wire representation at Blender's read boundary, before hashing and
transmission. Finite normals round to nearest even with four low mantissa bits
dropped (at most 2^-20 relative error), every NaN payload and sign becomes one
canonical quiet NaN, and infinities, subnormals, signed zero and all
non-attribute f32 payloads stay exact. The prefix memo compares the canonical
geometry hash, attribute descriptors and definitions exactly, with no float
tolerance and no substitution of old memo bytes: Blender's last-bit evaluation
noise maps to identical bytes and stays quiet, while large-magnitude edits and
NaN-to-finite changes always move the hash and request id. Wire v1 and C# peers
are unchanged.

The same-hash channel repair issue formerly listed as Medium issue #9 is fixed
in the current tree: a same-hash response reconciles the complete state it
owns from the same response plan the full apply writes — geometry helpers and
definition parts, native colour, the crease channel, generic attributes, and
instance row clouds with their `rotation`, `scale` and nested `child` channels.
Missing or structurally stale channels trigger a repair apply; an intact
answer still skips the apply and only ensures the node group is current. See
[docs/protocol.md](docs/protocol.md) §6.4.

The send-side failure issue formerly listed as Medium issue #6 is fixed in the
working tree: a failed socket write is terminal for that connection, not a
dropped frame. Grasshopper's `MiniWsClient` closes the socket on a write
failure, `LinkConnection` exits its sender and lets the blocked receive loop
wake, and the owning worker runs the normal teardown, clears the connected
state and reconnects with backoff. On Blender, a failed `ws.send` closes only
that socket and lets the `_on_connect` handler's normal cleanup release its
session; other sessions and the listener stay up. `MiniWsTests`, `LinkTests`
and `SendFailureSessionTests` cover write failures with reads blocked or a
healthy peer.

The bind-failure reporting issue formerly listed as Medium issue #17 is fixed
in the current tree: `GhServer` owns an explicit stopped/starting/listening/
failed lifecycle state and a per-attempt generation under its lock. `start()`
waits for the bound-acknowledgement event and returns True only once the server
is listening, or False with the exact `cannot listen on <port>: ...` cause
preserved; bind failures are not overwritten by worker cleanup or a later
`stop()`, and a successful bind clears the previous error. Stop/restart
transitions revoke the old generation so a stale worker cannot publish into a
newer server, and normal stops still report their stopped state.
`ServerBindFailureTests` covers port-in-use failure, recovery, the Start
operator, and normal stop reporting.

The transport memory-limit issue formerly listed as Medium issue #12 is fixed
in the current tree: the Blender WebSocket server passes the protocol 512 MiB
message cap to `websockets` `max_size` so oversized frames are rejected before
payload buffering (closing with WebSocket 1009), while the codec retains the
1 MiB header cap and its `too_large` refusal. The bridge incoming queue is
bounded at 32 items / 64 MiB (an empty queue still admits one frame up to the
512 MiB protocol cap) with an explicit `try_post_incoming` capacity API and
releases its accounting on every drain/get; an over-budget connection is
answered with `too_large` and closed without disturbing other sessions. The
server outgoing send queue uses the same 32-item / 64 MiB budget, with the same
single-frame allowance, and returns `False` from `send()` at capacity so the
stage retries instead of buffering.
Decoded sections are compact stdlib `array.array` buffers instead of Python
tuples, with the wire format unchanged. `test_transport_limits.py` and the core
codec boundary/fuzz tests cover the caps, overflow isolation, send refusal and
compact decode.

## objects/1 first-cut edges (2027-01-01)

- **Native Grasshopper operations strip ModelObject metadata.** Use the
  optional `Get Attribute` (leave Name empty or use `stageloom.metadata`) →
  native operation → `Store Attribute` wire, or rebuild the native objects.
  Stage Out does not infer a fallback object record for plain unannotated
  geometry; metadata-dependent names, layers, materials and hierarchy are
  omitted when attachments are not restored.
- **Material image textures are not transferred.** The material wire subset is
  viewport colour plus base/metallic/roughness/alpha/emission; image nodes warn
  on Blender extraction and use the fallback colour. Blender-only fields stay
  in `passthrough`.
- **Rhino native material projection is metadata-carried in this cut.**
  Material records and ordered slot references travel in the object attachment
  and readable `stageloom.material_slots` UserText; Stage Out restores the
  Blender material table from that metadata. Assigning a native Rhino render
  material (and reading native Rhino material edits back as primary-slot edits)
  is not implemented yet; extra slots and per-element indices still survive on
  the wire.
- **Blender names are the persisted identity.** Reopening a file after renaming
  an object looks like a new identity; within one live session the prototype
  and helper names follow renames. Unnamed GH-created duplicate siblings use
  the documented ordinal reconciliation fallback.
- **Stage-created material datablocks are copy-on-write.** Editing a shared
  source material in place across stages is intentionally not supported;
  changes create `<material>-<stage key>` copies.
- **Rhino material graphs** outside the declared PBR subset are not transferred
  and warn/fall back to viewport/diffuse colour. Material-less objects stay
  material-less on readback and never synthesize a material from a layer
  colour.
- **Stage In `Attributes` output is deprecated** for one release in favour of
  `Get Attribute` and will be removed in 1.0.
