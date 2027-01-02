# Changelog

<!-- Release posts are assembled from the version's section below, so write it for
     the person upgrading: what changed since the previous version, in their terms,
     and nothing else. No release ordinals; no internal churn that landed and was
     replaced inside the same unreleased window; no inventories of deleted code;
     and the post ends where this version's section ends, older sections are not
     repeated. The commits carry the engineering record.
     At publish time the GitHub release title is exactly "Stageloom <version>"
     (the theme sentence stays in the body), the body gains an Install block and
     an artifact table with SHA-256 hashes, and a SHA256SUMS.txt is attached. -->
Notable changes to this project, following
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Added

- **File-wide Play/Pause all stages.** With nothing selected, the Stageloom
  panel offers a **Pause all stages** / **Play all stages** button that freezes
  or resumes every Stageloom stage in the open file. Play releases only the
  stages the button paused; manual freezes, bake holds and disabled stages keep
  their own state.
- **Objects, collections, materials and hierarchy (`objects/1`).** Stage In
  emits one native Model Object `Geometry` output carrying readable
  `stageloom.*` UserText custom data and the lossless attachment payload,
  including nested block members and placements; Stage Out consumes native
  objects directly. The existing attribute pair is unified and renamed `Get
  Attribute` / `Store Attribute`: named geometry attributes keep their
  Blender-style type/domain channels, while an empty name or the reserved
  `stageloom.metadata` key carries metadata across native Grasshopper
  operations and rebuilds native `ModelObject`s. Blender keeps stage-suffixed
  helpers, material reuse/copy-on-write, style-only updates and rollback. The
  Stage In `Attributes` output is deprecated for one release and removed in
  1.0. Removed the branch's custom object/material nodes and Rhino
  projection/readback/query utilities.
- Protocol v1 gains the additive `objects/1` capability, object/collection/
  material header tables, base-object transforms, placement-object rows,
  per-element material index sections and shared colour-conversion vectors;
  legacy frames stay unchanged.

### Fixed

- Stage In no longer skips block definitions that carry per-face material
  indices (`mat.*.indices`), so multi-material meshes such as bathroom
  fixtures, furniture and windows stay in the Grasshopper and Rhino output.
- Staged objects keep their Blender transform on Stage In (native geometry
  placement and `stageloom.transform` custom data) and return to stack-local
  coordinates on Stage Out.
- Blender's stage output now labels its geometry with the staged object name
  and omits empty curve/point components from the Spreadsheet.
- Staged mesh/curve/point data carries the authored materials directly as
  well as on object slots, so evaluated Geometry Nodes output renders with
  its material.
- Instanced objects keep their authored identity, staged member name and
  material slots/data across Stage In and Stage Out; Spreadsheet instance
  components show the authoring prototype name instead of the internal
  definition helper.
- Readable `stageloom.path` now lists every Blender collection path of an
  object in one semicolon-separated string (`Root::Child;Root::Other`), ready
  to split with native Grasshopper text components; the native Rhino layer
  remains the primary path and Stage Out still restores all memberships.

### Tests

- New golden fixtures (`request-objects`, `response-objects`), metadata
  validation vectors, linear/sRGB vectors, headless extraction/apply/rollback
  tests and C# component/metadata checks, including transform round-trip,
  staged geometry naming/empty-kind pruning, data-material assignment and
  Object Info instance member identity/material round-trips.
- Refreshed the reference benchmark baseline to `2026-12-31-linux.json` after
  the T8/T12 performance work.

## [0.9.1] - 2026-12-29

This is a correctness patch on top of 0.9.0. It fixes three geometry edge
cases in the Grasshopper/Blender transfer: concave n-gons now tessellate
correctly on Stage In, invalid meshes with coincident corners are carried
instead of dropped, and nested collections keep their hierarchy when sent as
block definitions. There is no new feature, and protocol v1, the golden
fixtures and `out_hash` are unchanged.

**Upgrade:** rebuild and redeploy `Stageloom.gha`, then restart Rhino
(Grasshopper scans `Libraries` only on load), and install the 0.9.1 Blender
extension. The Blender add-on upgrades in place; existing `.blend` stages,
parameters, keyframes, helpers and animation are preserved. Protocol v1, the
fourteen golden fixtures and existing `.blend` files are unchanged: no
re-bake, re-freeze or migration is needed. 0.9.0 and 0.9.1 peers connect with
the handshake's version warning. Native Windows/Rhino acceptance remains
informal and 0.9.1 makes no formal native-parity claim.

### Fixed

- **Concave n-gons now tessellate correctly on Stage In.** Rhino mesh
  conversion used a constant-vertex fan that cut across doorway and window
  notches; concave wall faces now use Rhino's own
  `Polyline.TriangulateClosedPolyline`, so openings stay empty and the n-gon
  boundary still round-trips exactly to Blender.
- **Invalid meshes no longer drop Stage In blocks.** Meshes with coincident
  corner vertices (common Boolean debris Blender accepts) now cross both ways
  unchanged with a Grasshopper `Warning` on Stage In and a
  `geometry_invalid` response warning from Stage Out. The double-precision
  Rhino carrier keeps blocks valid for Model Object and Content Cache while
  Stage Out still re-encodes the same single-precision geometry and topology.
- **Nested collections keep their hierarchy in block definitions.** Each child
  collection of an instanced collection is now carried as its own nested
  definition with an identity placement instead of being flattened into the
  parent; sibling child collections keep their own level and mesh objects stay
  beneath them.

### Tests

- **171 core** and **582 Blender headless** tests plus the offline gate,
  fourteen golden fixtures, shared validation vectors and **922 C# checks**
  (plus the ten-case fixture-runner negative proof), including the two
  fixed-seed 10,000-case frame fuzz campaigns.
- **Coverage floors:** core **91.84%** (90% floor) and engine/geometry
  **85.97%** (80% floor).
- **Full gate:** `scripts/check-all` passed **26/26** (12/12 steps) in
  **192.8 s** alone with the 2026-11-17 baseline enforced (not rebuilt); all 26
  gated deltas were improvements (smallest -17.01% p50 on
  `roundtrip.full.settle_ms`), none above +5%. `scripts/scale` passed 38/38
  checks in 3.746 s (516.5 MiB peak RSS) and `scripts/soak --quick` passed 39
  cycles in 20 s; the full one-hour soak evidence remains the 2026-11-19 run.
- **CI** runs the quality gate on Blender **5.3.0 and 5.2.0** (the declared
  floor), alongside core Python 3.13 and 3.14.

## [0.9.0] - 2026-12-19

This is the release candidate for 1.0. It freezes protocol v1, adds a version
handshake between the add-on and plugin, and lets Grasshopper documents saved by
earlier versions gain new parameters and outputs on load. The stage panel is
compact, a stage's name is its Grasshopper key, and the SubD cage toggle is per
stage.

**Upgrade:** update both halves together: rebuild and redeploy
`Stageloom.gha`, restart Rhino (Grasshopper scans `Libraries` only on load), and
install the 0.9.0 Blender extension. Protocol headers are now `v: 1`; 0.8.x
peers used the pre-launch draft label and are refused with `proto_mismatch`, so
mixed 0.8.x/0.9.0 pairs do not connect. Existing `.blend` stages, parameters,
keyframes, helpers and animation are preserved: stages keep their old key as
their name, and a stack-level SubD setting migrates to every stage on that
stack. Older Grasshopper definitions keep their components, data and wires and
gain newer declarations on load, with no rebuild required. Native Windows/Rhino
acceptance is being tested with this candidate; 0.9.0 makes no formal
native-parity claim.

### Added

- **Add-on/plugin version handshake.** `hello` now carries the plugin's
  semantic `app` version and the `handshake/1` capability; Blender answers with
  `welcome` and refuses incompatible or malformed peers with `version_mismatch`
  before claiming a stage. Newer peer versions are accepted, older ones down to
  two minor versions back in the same major line, and every accepted pair with
  different versions warns visibly that behavior may differ; only identical
  versions connect silently. A legacy peer without the capability stays on the
  existing shims, connects, and is warned that the handshake was absent.
- **Grasshopper component `Read()` migration.** Stage In, Stage Out, Param,
  Attribute Get/Set, Point Cloud Points and Stageloom Connection gain newer
  declared inputs and outputs when an older document loads. Saved parameters
  keep their IDs, values and wires; Param keeps its saved optional-input list;
  no document rebuild is needed.

### Changed

- **Protocol v1 is frozen for 1.0.** The pre-launch draft header label `2` was
  renumbered to `1` across the codec, generated tables and golden fixtures; the
  framing layout is otherwise unchanged. The v1 wire contract is additive from
  here and a breaking change needs a version bump.
- **The stage card follows the compact layout.** The top row is the stage icon,
  inline name field, Pull, Freeze and—on mesh objects—a SubD toggle, followed
  by Bake stage and the Parameters box. A disconnected stage swaps its leading
  icon for the disconnected icon instead of spending a row on state text.
- **The stage name is the Grasshopper key.** New stages get predictable
  Blender-style names (`stage.000`, `stage.001`, ...), globally across the
  file. Editing the inline name rekeys the stage's parameters, animation,
  helpers, node group and modifier in place; the separate Label and Key rows
  are gone. Existing `.blend` stages keep their old key as the name so existing
  Grasshopper definitions continue to match, with the old display label
  retained in Diagnostics.
- **SubD cage is a per-stage toggle.** A button using Blender's Subdivision
  Surface modifier icon marks that stage's input base as a SubD cage,
  independently of other stages on the same object. The old stack-level
  setting migrates onto every existing stage of that stack. The now-unused
  clipboard permission was removed.
- **Secondary detail moved to Diagnostics.** Generator/no Stage In, one-way/no
  Stage Out, legacy labels, warnings, input-conversion notes and duplicate-name
  resolution now live in the collapsed Diagnostics panel. A duplicate-name
  conflict stays visible on the main stage card as an alert.
- **Duplicate names are flagged, not auto-suffixed.** Adding or duplicating a
  stage with an existing name (or renaming onto one) keeps the typed name and
  flags every claimant in `conflict` with an error warning; nothing sends or
  applies for them. Renaming to a free name or **Resolve duplicate name** in
  Diagnostics (which takes the next default name) clears it, with parameter
  data preserved.
- **Rhino 9 is the build and deploy target.** Build and deploy scripts default
  to Rhino 9 under wine; Rhino 8 is not a supported target from 0.9 onward.

### Tests

- **171 core** and **580 Blender headless** tests plus the offline gate,
  fourteen golden fixtures, shared validation vectors and **918 C# checks**
  (plus the ten-case fixture-runner negative proof), including the two
  fixed-seed 10,000-case frame fuzz campaigns.
- **Coverage floors:** core **91.84%** (90% floor) and engine/geometry
  **85.98%** (80% floor).
- **Full gate:** `scripts/check-all` passed **26/26** (12/12 steps) in
  **185.4 s** alone with the 2026-11-17 baseline enforced (not rebuilt); all 26
  gated deltas were improvements (smallest -18.18% p50 on
  `roundtrip.full.settle_ms`), none above +5%. `scripts/scale` passed 38/38
  checks and `scripts/soak --quick` passed 40 cycles; the full one-hour soak
  evidence remains the 2026-11-19 run.
- **CI** runs the quality gate on Blender **5.3.0 and 5.2.0** (the declared
  floor), alongside core Python 3.13 and 3.14.

## [0.8.2] - 2026-12-18

This is a reliability and correctness patch on top of 0.8.1. It fixes every
open product issue from the post-0.8.1 audit: connection and session isolation,
solve and playback ordering, atomic response application, strict validation of
incoming geometry, point and attribute fidelity, and bake/playback gating across
objects. There is no new feature, and the wire protocol, golden fixtures and
`out_hash` are unchanged.

**Upgrade:** rebuild and redeploy `Stageloom.gha`, then restart Rhino
(Grasshopper scans `Libraries` only on load). The Blender add-on upgrades in
place; existing `.blend` stages, parameters, keyframes, helpers and animation
are preserved. Protocol v2, the fourteen golden fixtures and existing `.blend`
files are unchanged: no re-bake, re-freeze or migration is needed. Generic
`FLOAT_COLOR` attributes now carry raw numeric values with no implicit
colour-space conversion; native `mesh.colors` and `pts.colors` keep their
explicit sRGB u8 conversion. Native Windows/Rhino acceptance remains informal
and 0.8.2 makes no formal native-parity claim.

### Fixed

**Connections and sessions**

- **Grasshopper clients are isolated by connection session.** Each accepted
  socket has its own document, capabilities and claimed stage keys. Requests
  route only to the owning session, a conflicting `hello` is refused with
  `duplicate_stage` without touching the active owner, closed-session frames
  are dropped, and a late standalone error can no longer overwrite a settled
  stage.
- **Disabled Stage In and Stage Out report effective capabilities.** `hello`
  now derives `has_stage_in` and `has_stage_out` from the components that are
  actually enabled and republishes when **Enabled** changes. A disabled Stage
  Out is treated as one-way (no wait and no apply) and a disabled Stage In as a
  generator; older Grasshopper senders keep their saved two-way behavior until
  the plugin is upgraded.
- **Socket write failures close only the failed connection.** A failed send is
  now terminal for that connection instead of dropping one frame: Grasshopper
  closes its socket, lets the receive loop wake and reconnects with backoff,
  while Blender closes only that socket so other sessions and the listener stay
  up.
- **The server reports bind failures instead of failing silently.** `start()`
  waits for the bind acknowledgement and returns the exact
  `cannot listen on <port>` cause; stop/restart transitions fence stale workers
  so an old generation cannot publish into a newer server.
- **Transport memory limits are enforced before buffering.** Blender passes the
  512 MiB message cap to the WebSocket layer so oversized frames close with
  code 1009 before payload buffering. Incoming and outgoing queues are bounded
  at 32 items / 64 MiB with a single-frame allowance when empty; an over-budget
  connection is answered with `too_large` and closed without disturbing other
  sessions, and a full outgoing queue refuses the send so the stage retries.
  Decoded sections use compact stdlib `array.array` buffers with the wire
  format unchanged.
- **Non-finite Param bounds no longer block schema publication.** Non-finite
  `min`/`max` become `null` (the bound is omitted) and a non-finite `step`
  falls back to the parameter's default, with a component warning. Publication
  commits its markers only after the frame encodes, and an unexpected sender
  failure is reported in LinkNotes without killing the sender thread.
- **Resolving a loaded duplicate key preserves the surviving stage.** Cleaning
  a resolved claimant's new-key namespace no longer deletes plumbing another
  live claimant still owns, so the survivor keeps its helpers, definitions,
  clouds and node group intact, including a frozen survivor's displayed output.

**Solves, playback and bake**

- **Each Grasshopper solve batch uses pinned, immutable inputs.** `rid`, params
  and held geometry are snapshotted when a batch starts; Stage In, Stage Out
  and Param read only that snapshot. A newer request updates accepted state and
  queues at most the next batch (latest per key wins) without changing the
  in-flight solve or starting a second one, and the answer carries the pinned
  `rid`. Late status writes and stale answers are dropped.
- **A refused `ref` invalidates held geometry.** Requests are validated before
  replacing accepted state. An unheld `ref` keeps the last accepted
  `rid`/params, still replies `unknown_ref`, invalidates the held geometry,
  drops pending and active solves, and answers no stage solve under any `rid`
  until Blender resends `full`; the full resend clears the invalidation.
- **Play Every Frame awaits same-frame requests instead of skipping them.**
  Delivered requests record an explicit wait identity, and the playback gate
  adopts and awaits a matching same-session/frame/inputs request. A previous
  frame, another session or changed inputs supersede it; abandoning a wait
  clears its `rid` and advances the nonce so a late answer cannot match a later
  request even with identical inputs.
- **Cross-object playback is topologically ordered and bake failures are
  scoped.** One topological stage order drives the per-frame gate across
  objects (upstream before downstream, modifier order within a stack). A bake
  scopes readiness and failures to the selected stage's dependency closure, so
  an unrelated broken two-way stage stays a diagnostic and cannot roll back a
  completed native bake, while a closure-stage failure still rolls back.

**Geometry, attributes and application**

- **Incoming frames are semantically validated before any Blender mutation.**
  A shared validator checks every geometry group's dtype, shape, count and
  completeness, rejects NumPy-coerced dtype mismatches, validates attribute
  descriptors strictly (malformed fields are noted and skipped like C#;
  malformed targets are a classified `bad_frame`), and makes instance row
  pairs all-or-nothing without truncation. Shared valid/malformed vectors run
  in both the Python and C# suites.
- **Response application is atomic with rollback.** Every response is fully
  planned and validated before Blender data is touched, and the commit phase
  runs under a stage snapshot. If any geometry, colour, crease, curve, point,
  attribute, definition, instance-row or node-group writer fails, the
  previously visible helpers, definitions, clouds and node group are restored
  without advancing `applied_out_hash`, `applied_topology` or the settled stage
  state. A fast channel snapshot keeps repeat-apply within its performance
  budget.
- **Same-hash responses repair every channel they own.** A same-hash answer
  reconciles geometry helpers and definition parts, native colour, creases,
  generic attributes, and instance row clouds with their `rotation`, `scale`
  and nested `child` channels from the same plan as a full apply. Missing or
  structurally stale channels trigger a repair; an intact answer still skips
  the apply.
- **Large and noisy f32 attribute values round-trip stably.** Generic `f32`
  attribute payloads now have one canonical wire representation at Blender's
  read boundary: finite normals round to nearest even with four low mantissa
  bits dropped, every NaN becomes one canonical quiet NaN, and infinities,
  subnormals, signed zero and all non-attribute payloads stay exact. The prefix
  memo compares the canonical geometry hash, descriptors and definitions
  exactly with no float tolerance: last-bit evaluation noise stays quiet while
  large edits and NaN-to-finite changes always move the hash and request id.
- **Generic `FLOAT_COLOR` attributes carry raw numeric values.** `FLOAT_COLOR`
  keeps Blender's raw `color` channels and maps directly to Grasshopper's
  0–1 `GH_Colour` range with no implicit colour-space conversion, so 0.5
  round-trips as 0.5. Native `mesh.colors` and `pts.colors` remain explicitly
  sRGB u8 and keep their scene-linear conversion.
- **Definition namespace tokens require canonical decimal indices.** `idef.`
  definition and part indices now use one ASCII decimal grammar with no leading
  zero except `0` and a signed 32-bit range. Non-canonical tokens such as
  `idef.00.*` are rejected as `bad_frame` before any mutation, and the hash
  order preserves distinct non-canonical names instead of collapsing them; C#
  matches both the parser and hash order.
- **Explicit point radii and native point-cloud colours survive the round trip.**
  Current Blender and Grasshopper senders emit `pts.radii` for every non-empty
  point cloud, including all-zero radii, and Grasshopper states its `0.01`
  default explicitly because Rhino's point cloud has no radius channel;
  Blender still defaults absent legacy radii to `0.01`. Grasshopper Stage Out
  now emits a point cloud's native colours as `pts.colors` on base geometry and
  block definitions instead of flattening it to bare points, while generic
  `pts` attributes still travel through `attr.*` without duplication.

### Changed

- **Large instance and crease writes are batched.** The remaining
  per-element Python loops in the Blender write path use single-threaded NumPy
  batches: 10k instance rows repeated apply fell from **81.88/91.93 ms to
  8.40/16.94 ms p50/p95** (first apply 84.30 → 11.97 ms), and a 100k-edge crease
  write fell from **42.94 ms to 5.38 ms**, with no wire, hash, fixture or
  file-format change.
- **The CORNER colour folding limit is recorded explicitly.** The native wire
  `mesh.colors` channel is per-vertex u8 sRGB, so an active CORNER colour
  attribute folds to one value per vertex; per-corner variation belongs in a
  named generic CORNER colour attribute, which travels intact.

### Tests

- **166 core** and **566 Blender headless** tests plus the offline gate,
  fourteen golden fixtures, shared validation vectors and **880 C# checks**
  across the codec fixture runner and console suites, including a fixed-seed
  10,000-case frame fuzz campaign in each language.
- **Coverage floors:** core **91.36%** (90% floor) and engine/geometry
  **85.40%** (80% floor).
- **Full gate:** `scripts/check-all` passed **26/26 in 192.0 s** alone with the
  2026-11-17 baseline enforced (not rebuilt); all 26 gated deltas were
  improvements (the smallest was -18.18% p50 on `roundtrip.full.settle_ms`),
  and no metric exceeded +5%.
- **CI** runs the quality gate on Blender **5.3.0 and 5.2.0** (the declared
  floor), alongside core Python 3.13 and 3.14.

## [0.8.1] - 2026-11-19

This is a patch release: the only user-facing change is a fix for **Clear
Bake** after a stack object was deleted. Everything else is release
engineering and test-harness hardening; there is no new feature.

**Upgrade:** rebuild and redeploy `Stageloom.gha`, then restart Rhino
(Grasshopper scans `Libraries` only on load). The Blender add-on upgrades in
place. The wire protocol, the golden fixtures and existing `.blend` files are
unchanged: no re-bake, re-freeze or migration is needed. Native Windows/Rhino
acceptance remains deferred, and 0.8.1 makes no native-parity claim.

### Fixed

- **Clear Bake no longer crashes after a stack object was deleted.** The bake
  marker's matching stages were enumerated lazily while unfreezing; unfreezing
  can rebuild the stage index and sweep helper objects, which invalidated that
  walk once a whole stack had been removed. The matches are now snapshotted
  before anything is unfrozen, so Clear Bake releases exactly the stages the
  bake froze and the deleted stack's helpers are swept cleanly. A regression
  test covers the deleted-stack case.
- **The test harness no longer loses its evidence.** The fake Grasshopper used
  by the headless suite writes its report atomically, so a concurrent poll can
  no longer read a half-written document and mistake it for "no requests"; and
  `scripts/test-blender` now prints Blender's native crash log when the suite
  dies on a signal, so a crash is diagnosable instead of silent.

## [0.8.0] - 2026-11-19

This is the architecture, speed and truth release. There are no new user-facing
features: the same stages, geometry, blocks, parameters and playback work the
same way, but the large modules behind them now have one owner each, the hot
paths are measured by a real regression gate, and the release artifacts are
reproducible from one version source. Correctness is pinned by fuzzing,
coverage floors, a 200-stage/100k-triangle/10k-instance scale run and a one-hour
churn soak rather than by happy-path tests alone.

**Upgrade:** rebuild and redeploy `Stageloom.gha`, then restart Rhino
(Grasshopper scans `Libraries` only on load). The Blender add-on upgrades in
place; existing `.blend` stages, parameters, keyframes, helpers and animation
are preserved. The wire protocol is unchanged: protocol v1, the same frames,
fixtures and `out_hash`, and no `.blend` migration. Nothing needs to be
re-baked or re-frozen for the upgrade.

**No native-parity claim.** Native Windows/Rhino acceptance is deferred until
after 0.8.0 and was not run for this release. The local gate runs Blender
headlessly on Linux and the C# suites under wine; the soak's native bake is
Blender's Geometry Nodes bake, not a native Rhino acceptance run.

### Changed

- **The core modules each have one owner.** The Blender engine is an explicit
  `Engine` object with per-stage `StageRuntime` records instead of a
  package-global hub; geometry I/O is split by kind behind one facade; the
  Grasshopper link is split into registry, connection, scheduler, protocol,
  publication and slot owners; and instance build/emit/definition handling is
  split from the table grammar. The behavior and public surfaces are unchanged,
  but cross-talk between lifecycle, request and geometry state now has a single
  place to be correct.
- **Geometry and codec behavior is pinned, not rewritten.** The wire bytes,
  fourteen golden fixtures, `out_hash` and the topology token are unchanged.
  The codecs still reject malformed headers, section tables, dtypes, UTF-8 and
  non-finite numbers as typed errors; geometry round trips cover meshes, SubDs,
  curves, points, attributes and instances, and the fixed-seed 10,000-case frame
  fuzz in each language produced only classified failures.
- **The hot paths are faster.** On the reference machine a fresh 100k-triangle
  mesh apply fell from **77.95/87.13 ms to 8.96/9.10 ms p50/p95** (−88.5%), and
  a 1M-triangle fresh apply fell from about **833 ms to about 85 ms**. The C#
  frame decode of a 100k-triangle frame fell from **0.4556/0.5167 ms to
  0.0050/0.0055 ms** (−98.9%), and decode plus typed mesh arrays fell by about
  **52%**. Playback remains within noise of the stored baseline; a clean
  publication now skips rebuilding an unchanged snapshot and schema.
- **Performance is a gate, not a smoke test.** `scripts/check-all` compares the
  best of three runs against the stored p50/p95 baseline and fails on any metric
  more than 5% slower. The release gate passed **26/26** checks in **181.1 s**
  with the baseline enforced.
- **There is one release version source.** `blender/blender_manifest.toml` is
  the only version literal; the build, install and test scripts read it through
  `scripts/version`, and `scripts/check-docs` keeps the C# hello string and the
  protocol example in sync. A second copy of the release version can no longer
  drift.
- **The release artifacts are reproducible.** The extension zip is normalized
  (sorted entries, fixed timestamps and modes, preserved compression) and
  validated after rewriting; the `.gha` is built with Mono `csc`
  `/deterministic`. Two builds in place and a third from a copied tree at a
  different absolute path are byte-identical for the same tree and toolchain.
- **Protocol tables are generated from one source.** The dtype, hash-order,
  attribute, warning, codec-error and fixture tables in both codecs now come
  from `protocol/sections.json`, and `scripts/check-protocol-tables` fails on
  drift. The protocol version itself is unchanged.

### Fixed

- **Deleting a whole stack object no longer leaks session state.** The object
  path removed the stage records and helpers but left the stage runtime, its
  verify request, its prefix memo entry and its playback report behind. The
  engine now prunes state for keys that no longer have a live claim, with a
  regression test; the modifier-deletion path was already clean. Long sessions
  that add and delete whole stacks no longer grow that bookkeeping.

### Tests

- **133 core**, **472 Blender headless** tests plus the offline gate, fourteen
  golden fixtures, and **689 C# checks** across the codec fixture runner and
  eight console suites, including a fixed-seed 10,000-case frame fuzz campaign
  in each language and deterministic geometry, attribute, instance and
  bake-marker round trips.
- **Coverage floors:** core **93.50%** (90% floor), engine/geometry **89.46%**
  (80%) and pure C# core **93.36%** (80%, with the two RhinoCommon files named
  as exclusions).
- **Scale:** `scripts/scale` builds 200 stages, exactly 100,000 triangles and
  10,000 instance rows, passes **38/38** structural checks in **4.58 s** with a
  **524.0 MiB** peak RSS. It is diagnostic and adds no timing gate.
- **One-hour soak:** **10,238 cycles** in **3,600.2 s** of stage/object/
  request/playback/bake/reconnect churn with **0 invariant failures**, **0
  unclassified exceptions**, **30/30** native Geometry Nodes bakes, **15**
  reconnects and RSS **368.6 → 399.0 MiB**, ending in a clean teardown.
- **Full gate:** `scripts/check-all` passed **26/26** in **181.1 s** alone with
  the baseline enforced; the worst positive delta was **+0.49% p50** and
  **+2.39% p95**, and no metric exceeded +5%.

## [0.7.0] - 2026-11-16

This release is about correctness rather than new features. Every stage is live,
a bake keeps its downstream chain consistent, multi-part blocks survive both
directions, and malformed frames or geometry produce a typed error or a visible
warning instead of a silent approximation. Duplicate stage keys are an explicit
conflict, and helpers survive rename, delete, load and multi-scene work.

**Upgrade:** rebuild and redeploy `Stageloom.gha`, then restart Rhino. The
Blender add-on upgrades in place; existing `.blend` stages, parameters,
keyframes and animation are preserved, and the removed cache fields are ignored.
There is no frame cache to migrate: use **Freeze** or **Bake stage** for offline
frames. A `.blend` whose stages share a key opens with `conflict` on the
affected stages; resolve each affected stage once in the panel.

### Changed

- **Every stage is live.** The custom frame cache and the per-stage **Live**
  toggle are gone. A delivered request is one solver step, one request is
  outstanding at a time, and an answer for a superseded request is dropped
  rather than replayed. A disconnected stage keeps its last output; **Freeze**
  holds it and native **Bake stage** is the offline per-frame path. The data
  root now holds logs only.
- **Blocks with several parts round-trip both ways.** A Grasshopper block
  definition can carry multiple geometry parts, including nested placements and
  per-part attributes; Blender sends and receives `parts`, and the optional
  `blocks/2` capability makes an unsupported peer explicit instead of silently
  collapsing the definition.
- **Bake keeps the dependency chain consistent.** **Bake stage** still freezes
  the selected stage's upstream chain, then triggers each downstream dependent
  once with the baked output and freezes it on that answer. Only the selected
  stage gets native bake data; **Clear Bake** removes only that stage's bake and
  the freezes it created. A dependent that needs per-frame offline output is
  baked in turn.
- **Stage labels are editable.** The label drives the modifier and helper names
  while the stage key stays immutable, so renaming a stage cannot break its
  requests, helpers or animation.
- **Parameter ranges are independent.** A Param can declare only a minimum, only
  a maximum, or a maximum of zero. int/float, vector, colour, value-list, text
  and bool values now migrate through a real type change instead of being
  dropped.
- **Helpers survive stage changes.** Helper objects, definitions and clouds are
  keyed by stage identity rather than object name, so rename, delete, undo,
  duplicate, load and two scenes on different frames no longer leak or
  cross-talk.

### Fixed

- **The codecs are total at the trust boundary.** Python and C# now reject
  malformed headers, section tables, dtype/length mismatches, invalid UTF-8,
  raw JSON control characters, lone surrogates and non-finite numbers with
  typed errors. C# validates attribute descriptors, mesh and curve sections,
  counts and array bounds before geometry code sees them, and both codecs format
  doubles exactly like Python's `repr` across the full finite range.
- **Geometry changes are detected by topology, not only by vertex count.** A
  same-count rebuild with different faces, a flipped quad diagonal and an n-gon
  reorder now rebuild the mesh; a position-only change keeps the fast path.
  Colour stays sRGB on the wire (linear float colours are converted), absent
  point radii clear the previous values, and mixed mesh/SubD groups and
  malformed curve arrays are rejected instead of paired or indexed blindly.
- **In-place applies stay fast after the topology check.** An `ok` response now
  carries an additive `geom.topology` token covering its base mesh/SubD cage and
  every block definition geometry group. When the token and the
  vertex/face/loop counts match a displayed helper, Blender updates positions,
  colours, creases and attributes without reading the polygon and loop arrays;
  a changed token rebuilds every mesh helper in that response, and a peer that
  sends none keeps the verified path. The token is not part of `out_hash`, is
  absent on error responses, and does not change the protocol version.
- **Approximations are visible.** Catmull-Rom fitting, missing Bezier handles,
  clamped NURBS order, dropped crease edges and ignored mixed groups now produce
  a counted stage warning instead of disappearing.
- **Grasshopper ownership is document-scoped.** Registries and claims belong to
  their document, RhinoCommon is read on the UI thread from snapshots, and a
  duplicate key is a strict per-stage `conflict` rather than a last-writer
  merge.
- **Transport and playback cannot cross-talk.** The WebSocket client verifies
  the handshake, caps a frame before allocating it, and handles close,
  continuation and fragmentation correctly. Playback checks supersession before
  every wait, stale errors are scoped to their request id, and a stopped connect
  cannot revive or clear the next outbox.

### Tests

- 110 core tests; 423 Blender headless tests plus the offline gate; fourteen
  golden fixtures; the C# codec and its seven console suites; the installed
  extension round trip. `scripts/check-all` passes in 116.0 s on the development
  machine.

## [0.6.0] - 2026-11-14

Grasshopper's endpoint is now configurable and saved for the whole
installation, bakes show their progress, block instances land correctly in
non-metre Rhino documents, and a dependent stage's changed output reaches
Blender. Stage keys are now strictly unique: a duplicate is split at runtime,
and a key restored by a file or undo is a visible conflict resolved per stage.
This milestone also brings the reference performance matrix and the non-metre
units matrix.

**Upgrade:** rebuild and redeploy `Stageloom.gha`, then restart Rhino. The
Blender add-on upgrades in place; existing `.blend` stages, parameters and
animation are preserved. No protocol change. A saved endpoint is global to the
Rhino/Grasshopper installation, and documents that only contain Stage In and
Stage Out still connect to it; the new **Stageloom Connection** component is
optional. A `.blend` that already contains a shared stage key opens with the
conflict shown on every affected stage; use **Resolve duplicate key** once per
duplicated stage.

### Added

- **The Grasshopper endpoint is configurable in the plugin.** A new
  **Stageloom Connection** component (Stageloom tab, Settings) validates the
  loopback port, applies it immediately and saves it for the whole
  Rhino/Grasshopper installation, so a document with only Stage In/Stage Out
  reconnects to the saved port after a restart without a settings component on
  the canvas. `STAGELOOM_PORT` remains a development fallback; a valid saved
  setting wins over it, which wins over 59130. The link stays loopback-only
  (`127.0.0.1`; `localhost` is normalized) and the wire protocol is unchanged.
  The Blender panel now shows the full endpoint instead of only the port.
- **Resolve duplicate key.** A stage whose key is claimed by another object or
  stage shows the conflict in the N-panel and offers **Resolve duplicate key**.
  The action gives that stage a fresh random key, moves its parameters and
  animation, and leaves the other claimant on the old key.
- **Bakes show their progress.** While the native bake steps the scene range,
  Blender's cursor progress number follows the baked frame, so a long bake no
  longer looks stalled. The counter clears when the bake finishes or fails.
- **The reference performance matrix is in the repository.** `scripts/bench`
  builds the plan's reference scenes - 10k/100k/1M triangles, a 13× instance
  definition, a three-stage chain and live playback - and fails when a budget
  regresses. The 2026-11-14 Linux baseline is recorded in `benchmarks/results/`:
  the 100k round trip is 13.5 ms against a 50 ms budget and a 13× instance
  prefix plus encode is 10.5 ms against 100 ms.

### Changed

- **Runtime duplicates keep the original's identity.** Shift+D, Alt+D,
  copy/paste, scripted copies and append/link split the new claimant from the
  key its original already owned, even when either object was renamed. If the
  original is gone, the remaining claimant keeps the key.
- **A loaded or undone shared key is a conflict, not a silent split.** Both
  stages show an error naming the key and the claimants, and no request or
  answer is processed for that key until one stage is resolved. Same-object
  duplicate keys are detected too.

### Fixed

- **Clear Bake asks before deleting a bake.** Deleting a stage's native Geometry
  Nodes bake is not covered by Blender's undo, so the panel now says the action
  is permanent and asks for confirmation when a bake exists. Clearing a stage
  with no bake stays a no-op without a prompt.
- **Block instances place correctly in non-metre Rhino documents.** Instance
  definition geometry was converted between document units and the wire's
  metres, but the placement translation was not: in a millimetre document a
  block whose definition was 1000× larger stayed at its metre coordinates, so
  it landed near the origin. Stage In and Stage Out now convert the translation
  and leave the rotation/scale part of the matrix unchanged. Metres documents
  are unaffected.
- **A dependent Grasshopper stage now pushes a changed output to Blender.** When
  one Blender parameter feeds a source shared by two Stage Out branches, a
  request-driven solve recomputes both branches, but only the requested stage
  answered. Grasshopper showed both results while the second Blender object kept
  its old output. A Stage Out outside the request context now answers with its
  own last request id when its output changed, unless it has a newer request
  queued (that solve reads its inputs and answers the newer id).

## [0.5.2] - 2026-11-13

Baking a stage whose output contains nested instances no longer crashes
Blender. The native bake owns the node graph while it steps frames, and the
add-on no longer rebuilds or inspects that graph from the per-frame stage pass.

**Upgrade:** rebuild and redeploy `Stageloom.gha`, then restart Rhino. The
Blender add-on upgrades in place; existing `.blend` stages, parameters and
animation are preserved. No protocol change.

### Fixed

- **Baking nested instances no longer crashes Blender 5.3.** A stage output
  with a nested Instance-on-Points chain - an instance whose definition itself
  places instances - could segfault the native bake job because the add-on
  inspected and rebuilt the node graph from `frame_change_post` on every frame.
  The group is now built once before the bake and held read-only for the job.
  Instance rendering and playback are unchanged. Rebake after a Grasshopper
  definition-topology change; a bake keeps the graph it started with.

## [0.5.1] - 2026-11-13

Grasshopper now recomputes only the stage Blender asked for. A definition can
have a generator stage with no Stage In, a stateful output can run live outside
the frame cache, and a Stage In with no Stage Out no longer blocks playback.
The N-panel also draws correctly on Blender 5.3 with several stages.

**Upgrade:** rebuild and redeploy `Stageloom.gha`, then restart Rhino. The
Blender add-on upgrades in place; existing `.blend` stages, parameters and
animation are preserved. Protocol v1 gains two optional `hello` fields
(`has_stage_in`, `has_stage_out`); older peers keep their saved behavior. A
stage saved before this release keeps its Live checkbox value; Live is the
default for new stages.

### Added

- **Selective stage solves.** A request queues one stage key; Grasshopper
  expires only that stage's Stage In, Stage Out and Params, and only that Stage
  Out answers. Unrelated branches keep their cached outputs, one request
  produces one answer, and a stateful solver advances once per frame instead of
  once per solve pass.
- **Generator stages.** `hello` publishes `has_stage_in`; a definition with no
  Stage In is driven only by Params, and its request id no longer depends on
  the object's geometry.
- **Live stages.** A stateful output (a solver step) can bypass the frame
  cache: it sends only when its own inputs or the playhead move, and a
  same-request output change no longer resets its generation. Live is on for
  new stages and has a hover description; untick it for a deterministic stage
  that should replay from the cache.
- **One-way stages.** `hello` publishes `has_stage_out`; a Stage In with no
  Stage Out still receives geometry, but Blender does not wait for, apply or
  cache a response, and timeline playback no longer blocks on it.
- **N-panel.** The generator label uses Blender 5.3's icon set, and one failing
  stage draws an error row instead of hiding every stage after it.

### Changed

- **Blender 5.3 is the 1.0 target**, with Blender 5.2 remaining the
  compatibility floor.

### Fixed

- **Playback no longer stalls on a definition without a Stage Out.** A
  Stage In-only stage is treated as a one-way feed instead of waiting for an
  answer that cannot come.
- **A stale answer cannot reset a stage.** It no longer clears a newer pending
  request or bumps the generation; for a live stage it is dropped rather than
  cached.

## [0.5.0] - 2026-11-12

Play Every Frame now waits for each stage, a stage can bake natively for
rendering, and new Param nodes stay compact until you open them. A file with no
stages no longer pays for engine work, and an edit with Grasshopper closed no
longer reads the stage prefix.

**Upgrade:** rebuild and redeploy `Stageloom.gha`, then restart Rhino. The
Blender add-on upgrades in place; existing `.blend` stages, parameters and
animation are preserved. Each stage's node group is rebuilt once to add its
native Bake node, and the frame cache refills once after the upgrade. Protocol
v1 is unchanged.

### Added

- **Play Every Frame waits for each stage.** In **Play Every Frame**, the
  stage pass runs synchronously in `frame_change_post`, so the playhead
  advances only after the current frame's Grasshopper output has been applied;
  cached frames replay, and a disconnected stage keeps its last output.
  **Frame Drop** keeps the existing latest-wins behaviour. A new **Sync wait
  limit** preference caps one stage's wait per frame; 0, the default, waits
  until the answer or a disconnect.
- **Stages bake natively for rendering.** Each stage node group now carries a
  native Geometry Nodes Bake node. **Bake stage** arms the same per-frame gate
  while Blender's bake job steps the scene frame range, then freezes the stage
  so no further Grasshopper requests are made; renders read the baked data
  directly. **Clear Bake** deletes the native bake and unfreezes the stage. The
  bake follows Blender's own bake target, so save the `.blend` to keep a packed
  bake.
- **Param nodes hide their unused optional inputs.** A new Param shows Key,
  Label and Type; the chevron at the bottom of the node (or the right-click
  menu) reveals Default, Min, Max, Step, Values and Group, and **Hide unused
  inputs** removes the optional fields with no value and no wire. An input with
  a value or a wire always stays visible. The parameter list is saved with the
  definition, so the choice sticks. Existing definitions open unchanged.

### Changed

- **A file with no stages costs nothing per update or per frame.** The engine
  no longer registers its timer or its depsgraph/frame handlers until the file
  has a Stageloom stage. Adding, loading or undoing a stage brings them back;
  the load/undo/redo hooks stay registered so that can happen.
- **Edits with Grasshopper closed skip the stage read.** With no client
  connected, an ordinary edit keeps the last output without re-evaluating the
  stage prefix. Frame changes, file loads, undo/redo and Pull/Push still read:
  a cached frame may answer them, which is what keeps cached playback and
  renders working offline.
- **One less depsgraph evaluation per edit.** A pass that is already going to
  clone every stack prefix no longer forces a separate evaluation first; the
  clone sees the pending edit and retires the memoized prefix. A pass that
  touches only some stacks still drains them to the handler first.

### Fixed

- **A driven Param default no longer resets the frame cache.** The declared
  default is only the fallback used when no value has been sent, so it is no
  longer part of the definition identity. A definition that drives a Param's
  Default input (a frame value, for example) republishes a different default
  every solve; that used to reset the stage generation and discard every cached
  frame on each playback step. Labels, types, groups, ranges and value lists
  still count as declaration changes.

## [0.4.1] - 2026-11-07

A bug-fix release for multi-stage stacks. Stage Out now handles n-gons and
holey n-gons, responses are gated to real requests, stages follow the modifier
stack, surface objects are refused cleanly, and file-load state is reset before
verification. Protocol v1 is unchanged.

**Upgrade:** rebuild and redeploy `Stageloom.gha`, then restart Rhino. The
Blender add-on upgrades in place; existing `.blend` stages, parameters and
animation are preserved.

### Fixed

- **Stage Out handles meshes with n-gons.** Rhino mesh n-gons were encoded with
  boundary vertex indices where fan-face indices were required, so any stage
  whose input contained a face with more than four sides failed with
  `Object reference not set to an instance of an object.` Stage Out now uses
  `MeshNgon.FaceIndexList()` and validates the boundary. The live report was a
  second stage after a modifier chain that produced pentagons.
- **Holey or slit n-gons are sent as their fan faces, with a warning.** The wire
  format carries one polygon per face and cannot express an inner boundary, so
  an n-gon with holes or a slit is no longer collapsed to its outer boundary.
  Its underlying faces travel unchanged (topology preserved) and the response
  carries an `ngon_holes` warning. Callers with no warning channel get a
  readable `FrameException` instead of a silent topology change.
- **Multi-stage responses are gated.** A document-wide solve can run a stage
  whose Stage Out has no request; the empty `rid=""` response is no longer sent,
  and Blender ignores missing/empty request ids and missing output hashes. Stage
  In and Stage Out now report their own status, an active error evicts its
  cached answer, and frozen or disabled stages keep their last output.
- **Stage order follows the modifier stack.** Dragging a stage modifier now
  changes the evaluation and request order; the stale stage-record order is no
  longer authoritative. The affected downstream prefix entries are discarded
  after an apply, so a downstream stage sees the upstream stage's current
  output instead of the pre-apply helper.
- **Surface objects are refused cleanly.** Blender 5.2 cannot give a surface
  object the Geometry Nodes modifier a stage needs, so Add Stage explains that
  and asks for a mesh instead of creating a stage record and crashing. The
  unreachable multi-stage surface error is gone.
- **A file load cannot replay the old session's requests.** Every saved request
  id and Pull permit is cleared on load, so a response queued before the
  verification request cannot apply, and a stage saved frozen stays parked.
- **Null SubD and block entries are skipped.** A null SubD no longer reaches
  the control-net encoder, and null definition objects are ignored instead of
  raising during Stage Out. A block definition with no usable objects is now
  skipped with a warning instead of producing an empty block and instance row.

## [0.4.0] - 2026-10-29

Stageloom is the new name for GH Stack. This release also carries curve and
wire-edge attributes, moves the frame cache to the extension's user data
directory, and prepares the add-on for a future extensions-platform release.

**Upgrade:** remove the old GH Stack add-on and `GhStack.gha` before installing
0.4.0. The extension id, Python package and C# assembly changed, and the old
`.gha` shares component GUIDs. Protocol v1 is unchanged; existing `.blend`
stages, parameters and animation are preserved; helper, scene and modifier names
migrate on load. The old frame cache is not read.

### Added

- **Curves and curve points carry attributes.** Stage In attaches `crv`-group
  attributes to each curve: `CURVE` values one per curve, `POINT` values sliced
  by `crv.counts` into one list per curve. `Attribute Get` now reads them from
  curves; `Attribute Set` recognises the `CURVE`/`POINT` domains on a curve.
- **Wire meshes export as curves and points.** A mesh with no faces sends one
  two-point curve per loose edge, so EDGE attributes (`Top`, `Diag`, ...) stay
  one-per-curve, and vertices with no edge become a point cloud. Loose edges and
  vertices beside a face mesh take the same path. A `Mesh to Curve` node is no
  longer needed and is now lossy for edge attributes.

### Changed

- **The frame cache and logs live in the extension's user data directory** by
  default, not `~/.local/share/gh-stack`. The Data root preference still
  overrides it. The old cache is disposable and is not migrated.

### Fixed

- **A face-less mesh no longer silently disappears.** `BuildMesh` only
  compacts when the mesh has faces; otherwise `Compact()` removed every
  unreferenced vertex. A face-less mesh that still reaches Stage In also adds a
  runtime note.

## [0.3.1] - 2026-10-21

The post-0.3.0 review pass: a multi-stage dirty pass is about 2.5× faster, an
answer that drops an attribute no longer leaves the old one behind, Stage In
survives a malformed frame, and a file load restores a lost engine timer. The
wire protocol is unchanged, so the add-on and plugin upgrade independently;
rebuild and redeploy the `.gha` for the plugin fixes and restart Rhino.

### Added

- **A registration report and a tick-rate probe for the Python console.**
  `engine.registration_report()` names the loaded engine module, the registered
  timer, the handler counts (both the development and the extension install
  path), the stage index, the dirty set and the hot deadline;
  `engine.tick_rate()` measures this generation's timer passes per second. They
  make a session that behaves differently after a reload diagnosable without
  guessing. The reload-only viewport hitch they were built for remains parked:
  the first trace found one engine generation and no clone, apply or send work
  while it happened.

### Changed

- **One depsgraph update serves every stage prefix on a dirty pass.** On
  FiraTower's 73-object scene three Cube stages paid a clone, an update and a
  cleanup each (~115 ms per dirty pass); the prefixes are now cloned together,
  read after one update, and removed in one guarded cleanup. The same pass
  costs ~46 ms and an idle pass ~1.5 ms (measured 2026-10-21). A single-stage
  object still pays its one update.
- **A schema is published only when it changes.** A stage's parameter list is
  no longer re-published on every solve; reconnect, Stop and unregister clear
  the cached signature.

### Fixed

- **An answer that drops an attribute removes it.** Generic attributes are
  reconciled against the frame's descriptors on every apply, definition helpers
  included, and the native colour channel is cleared when the answer carries no
  colours. `crease_edge`, `position` and leading-dot internals stay protected.
  A removed attribute or colour used to survive on the helper.
- **A definition-only answer is applied once.** The missing-payload check now
  looks at the helper each section group actually writes - base geometry,
  `idef.<i>` definitions and instance rows - so an output made only of block
  definitions is no longer re-applied on every pass.
- **Stage In survives a malformed frame.** Building the stage geometry is
  guarded: a bad frame becomes a stage `error` with a runtime message and the
  component stays alive for the next answer. A malformed string attribute is
  skipped with a note while valid attributes in the same frame still attach.
- **One solve per slot.** A scheduled solve is in flight from the delegate
  start to `SolutionEnd`, and the 250 ms retry skips it; a 30 s watchdog
  recovers a missed end. That removes the duplicate solves that were the first
  hypothesis for the 300–800 ms instance latency; the live re-measure is still
  pending.
- **A non-finite parameter no longer produces an invalid frame.** NaN and the
  infinities fall back to the schema default, and frame encoding classifies the
  failure as `bad_frame`, instead of emitting JSON the C# side rejects.
- **A reconnect always stops its sender.** The receive loop stops and joins its
  sender on every exit path, so an abrupt reset no longer leaves the old sender
  alive beside the new one.
- **A warm cache stays bounded.** The hot cache keeps the received frames plus a
  running byte total, evicts in O(1), and replays by decoding, so a long session
  no longer accumulates Python object graphs.
- **Message handling uses a stage index instead of scanning the scene.** The
  response, schema, hello, error and stall paths resolve a key through a direct
  index rebuilt on register, load and undo and patched on add, remove and split;
  a renamed or newly added object is picked up without a full-scene scan per
  message.
- **A file load restores a lost engine timer.** The fallback called
  `bpy.app.timers.engine.register`, which does not exist, so a load that had
  lost the persistent timer raised instead of re-registering it.

### Known limitations

- **The instance-latency re-measure is still pending.** Duplicate solves are
  fixed, but the 300–800 ms Stage In update with one geometry instanced 13× has
  not been re-measured with the rebuilt `.gha`; preview off remains the
  mitigation.

## [0.3.0] - 2026-10-20

The live-sync release: edits reach Grasshopper as they happen, stages gain a
full lifecycle (Pull, Freeze, Key all, Purge orphans), duplicated stacks become
independent, and the add-on and plugin share Blender's icon set.

### Added

- **Pull and Freeze.** Pull asks Grasshopper for a stage's output again without
  touching the frame cache; Freeze parks a stage - no requests, no cache replay,
  the output stays - and Pull is how a frozen stage is refreshed on demand. A
  frozen stage reports `frozen`; a stage no document has ever answered reports
  `unbound`.
- **Key all.** One button keys every parameter of a stage at the current frame;
  integer, boolean and value-list keys hold (constant interpolation), text is
  not animatable. Value-list parameters are keyed on their real value property,
  which is what makes them animatable at all.
- **Purge orphans.** Parameters removed in Grasshopper keep their properties and
  keyframes (protocol §4.2); the Diagnostics panel lists them and purges them
  explicitly.

### Changed

- **The default server port is 59130** (was 9130, where BlenderKit sits - the
  two fought over the loopback). A saved preference still on 9130 is moved once
  on register, with a notice in the console. The plugin's default endpoint and
  `tools/fake_gh` carry the same number, so a stale `.gha` needs a rebuild and
  a Rhino restart only if you rely on the default.
- **The stage lifecycle is the modifiers panel.** The viewport, render and
  edit-mode toggles are the enable switch (a stage is active while visible in
  any context), drag reorders it, and deleting the stage's modifier removes the
  stage with its helpers, block definitions and parameters. The N-panel keeps
  Add Stage, Push, Pull, Freeze, Key all and the key copy; its enable checkbox
  and trash button are gone.
- **Push skips frozen stages** entirely.

### Fixed

- **An idle session no longer forces a depsgraph evaluation every tick.** The
  drain that keeps a pending edit from being swallowed by the prefix clone now
  runs only when the pass has work. In the GUI Blender's event loop delivers the
  update itself; the per-tick `update()` was a main-thread cost the viewport felt
  as choppiness. An idle tick also skips the Edit Mode scan. Diagnostics now
  shows the session's clone, apply and send counts, so work that climbs while
  nothing is being edited is visible.
- **A duplicated stack gets its own stage.** Object duplication copied the stage
  key, cache namespace and node group, so both objects rebuilt one group for
  whichever ran last and each drew the other's helpers. The copy is now split on
  its next pass (or on load): it gets a new stage key, cache namespace, node
  group and helpers, shows `unbound` until it is wired into Grasshopper, and its
  parameter values, keyframes and drivers move to the new key with the stage.
  The original keeps its key, helpers and animation.
- **Live updates follow Blender's dependency graph, instead of a description of
  it.** Modeling and value edits now reach Grasshopper without a Push or Pull:
  - **Edit Mode syncs while the mode is open.** Edits live in the BMesh until
    the mesh is flushed; the engine may have been sending the pre-edit cage the
    whole session. The prefix is now flushed, read from the evaluated object,
    and a head-of-stack stage sees shape keys too - the base datablocks were
    blind to them.
  - **Every object in Edit Mode syncs, not only the active one.** Multi-object
    editing gives each selected object its own BMesh edits; a stroke on a
    non-active stack object used to leave the datablock stale, so the pass
    replayed the cached frame. Push and Pull now flush their target before they
    build the request, which is what makes a manual push actually carry the
    stroke.
  - **An edit can no longer be lost between the tag and the pass.** The engine
    drains the depsgraph at the start of every tick, before its own prefix
    evaluation can mute the handler - the "randomly stops until Push" failure.
    A watchdog names and clears a prefix guard that a failed pass left up, on
    the next tick and on every reload.
  - **Any depsgraph update retires the memoized prefix.** The old revision kept
    a list of "what a prefix reads"; a reference nobody listed was a change
    nobody saw. One generation counter now moves on every tagged update and
    every engine write, so tagged is tagged.
  - **A slow or lost request heals itself.** A request still outstanding after
    a second is superseded by the current state (Grasshopper coalesces solves,
    so it works on the newest values, not on a stale backlog); a standalone
    `error` releases the pending wait instead of sitting out the timeout; an
    `unknown_ref` resend bypasses the frame cache so the promised full send
    actually goes out; a Pull permit is spent by the send it caused, not before
    it.
  - **A cleared helper is re-applied.** If helper data is emptied out of band
    (a script, an undo), the applied-out-hash skip refused every answer - Push
    included. A frame that names geometry over empty helpers is re-applied.
  - **Waiting is cheap.** While an answer is outstanding, a pass returns before
    it reads the prefix: measured on a 51k-vertex drag, 62 prefix clones for 13
    sends became 6 for 4, and the engine's main-thread share dropped from ~45%
    to ~10%. The idle cadence is 20 ms (was 50 ms), so a Grasshopper-side
    change applies sooner.
  - **A reconnect or a file load asks Grasshopper once** instead of replaying
    the cached frame, so a restarted Grasshopper or a changed document no
    longer needs a Pull.
- **A cancelled transform, an undo, or a reverted parameter snaps Grasshopper
  back.** The response cache stores Blender's output, not the client's input:
  cancelling a move (or undoing it, redoing it, or returning a slider to an
  earlier value) makes the request id return to a cached frame while
  Grasshopper still holds the intermediate state, and the cached answer used
  to suppress the send. The engine now remembers the last request the
  connected client was told and only lets the cache answer that state;
  otherwise it applies the cached output for Blender and still sends the
  current state. Undo and redo also re-assert the client-side geometry
  bookkeeping, which the saved stage record rolls back with the undo step, so
  the first request names what Grasshopper actually holds.
- **A solve answers the request its inputs were for** (plugin). Stage Out read
  the slot's request id at the end of its solve, so a request arriving
  mid-solve could be answered with geometry the solve had read before it: the
  stale frame parked under the new id until a cache reset. The solve now pins
  the request id it started with and answers that. The `.gha` is rebuilt and
  deployed; **Rhino must be restarted** to load it (Grasshopper scans Libraries
  on load only).
- **The Diagnostics panel shows the recent sync activity** - the last depsgraph
  updates, sends, applies and resets, plus the ages of the last trigger, send
  and apply, per-stage clone/encode/answer/apply timings, and a "no send"
  reason when a pass that saw the scene move stayed quiet - so a stall is a
  visible chain instead of a guess.
- **Documents saved before the `Attributes` output existed open and run again.**
  A Stage In loaded from such a document used to throw
  `Parameter "Attributes" does not exist` and pop a dialog on its first solve.
  The plugin now skips writes to an output the loaded component does not have;
  the older component keeps its older output list.
- **The add-on no longer re-enables a stage's modifier.** Every engine pass used
  to write the viewport and render flags back on, undoing the toggle the moment
  it was flipped; the flags are read now, and only seeded when the stage is
  created.
- **Lost plumbing is rebuilt on load.** Helpers or a node group deleted before a
  save come back on reopen (marked `unbound` until an answer), instead of the
  stage silently evaluating the wrong prefix.

### Known limitations

- **Instance-heavy definitions can be slow.** One geometry instanced 13× made a
  Stage In update take 300–800 ms in Rhino, while a plain cube stayed instant;
  turning off component preview lowers the delay. The cause is not measured yet
  and transport is ruled out.

## [0.2.2] - 2026-10-18

A conversion patch: cyclic NURBS curves are exact in both directions. A cyclic
curve used to arrive in Rhino 262 mm off its Blender shape and come home as an
approximate cubic fit; both problems are fixed at the source.

### Fixed

- **Cyclic NURBS curves are exact in both directions.** The wire-side builder
  passed Blender's NURBS *order* to `NurbsCurve.Create`'s *degree* parameter, so
  every cyclic curve was built one degree too high (the reported FiraTower
  curve sat 262 mm off its Blender shape). The too-high degree then defeated the
  encoder's exact-span guard, so the curve came back as a cubic fit with a
  `curve_approximated` warning, and cyclic curves with weights silently lost
  their periodicity. Curves whose knots match Blender's NURBS modes
  uniform-open, clamped-uniform, uniform-periodic - now travel as one wire NURBS
  with their order, knot mode and cyclic flag, and come back as one spline
  instead of a span split. No protocol change; the `.gha` needs a rebuild and a
  Rhino restart to pick it up.

## [0.2.1] - 2026-10-17

A hygiene patch: the add-on is extension-platform ready (online access,
permissions, licence, packaging), the plugin's threading and key registry are
made safe, and both codecs now agree on exactly what they accept.

### Added

- **Behavioural coverage for the plugin.** `GhStackLinkTests.exe` drives the
  real `GhLink` against a scripted fake server - hello content, stage and
  parameter publishing, slot bookkeeping, error answers, unowned-key pruning,
  teardown - and runs with layer C. The solve half still needs Rhino.
- **`unknown_stage` answers.** A request for a key no component owns is
  answered with the protocol's error instead of being left to the timeout, and
  the stage shows it.
- **Instance counts.** The response header's `counts` now carries
  `definitions` and `instances`, so a definition mismatch is visible without
  decoding sections.

### Fixed

- **The plugin's thread-safety cluster.** `Stop()` actually stops the socket
  thread and runs when the last component leaves; `slot.Params` is published as
  a snapshot (the torn read is gone); the heartbeat timestamp and the
  hello-per-connection flag are atomic; slots and stage parameters are bounded
  to keys the document's components own, reconciled at solve end. A SubD crease
  that cannot be mapped now warns, and every conversion warning carries a real
  code instead of a blanket `"conversion"`.
- **The decoders are total and symmetric.** The C# `Decode` no longer throws on
  a numeric section `name`, a string, negative or overflowing `bytes`, a
  non-array `sections`, or 1000-deep nesting; `NaN`/`Infinity` are rejected on
  both sides (Python accepts them by default); a header over the cap is
  `too_large` on both sides; the `v` boundary is pinned by console cases.
  `proto_mismatch` and `too_large` are actually sent now - an error frame
  precedes the drop - and `FormatDouble`'s claim matches its behaviour.
- **Cache eviction is linear.** The index found the oldest entry with a scan
  and re-summed the total per removal - quadratic in the structure every
  response touches. A lazy heap and a running total replace it.
- **Unnamed block definitions can no longer collide.** The graph-side fallback
  name is a content identity (own sections, nested rows, recursive children),
  so two different contents never share `GHStack <hash>`.
- **An `int` parameter rounds like Python does** (banker's rounding, overflow
  to the neutral value) in defaults and in the wire cast.
- **The `log_level` preference works**: `Quiet` silences the `[gh-stack]`
  console diagnostics, `Info` (the default) prints them; stage states stay in
  the panel either way.

### Changed

- **Extension-platform hygiene.** The server is gated on Blender's Online
  Access (the `network` permission contract) and says so in the panel when it
  is off; the add-on no longer touches `sys.path` (the development install
  places `websockets` on Blender's addons path instead); `files` and
  `clipboard` permissions are declared; the licence and copyright read
  GPL-3.0-or-later everywhere; `bl_info` is generated from the manifest by
  `scripts/install-addon`, so the version has one owner; `build-extension`
  pins the wheel's SHA-256, validates the built zip and refuses to ship
  platform-specific files; a pinned `ruff.toml` defines the lint scope; and
  the README's Requirements section explains what to do with Blender alone
  (`tools/fake_gh`).
- **Keepalive described as it is.** Protocol §2 documents the transport's 5 s
  ping / 20 s timeout and marks the application-level `ping`/`pong` messages
  reserved; §4.6's `proto_mismatch` row matches both sides' behaviour.

## [0.2.0] - 2026-10-17

Fifth release: named attributes travel with the geometry both ways, Grasshopper
blocks cross as Blender instances and back - nested blocks included - and the
helper data moves into a dedicated `GH Stage` scene so the outliner stays yours.

### Added

- **Attributes travel with the geometry, both ways.** Blender's named attributes
  - every type it has (floats, ints, booleans, strings, vectors, 2D/4D values,
  colours, quaternions, 4x4 matrices, `INT8`, 2D pairs) and every Mesh domain
  (POINT, EDGE, FACE, CORNER), plus point clouds - are serialized as `attr.*`
  sections with a descriptor each, and attached to the Rhino geometry's
  UserDictionary, so they ride along with duplication and transforms. Stage In
  fills them, Stage Out sends back whatever the graph attached. On the Blender
  side the format round-trips through `mesh.attributes` / `pointcloud.attributes`
  (layer B covers every type). The active colour attribute and edge creases keep
  their native channels, so nothing travels twice.
- **`Attribute Get` / `Attribute Set` components** (GH Stack → Attributes) read
  and write attributes in a definition; Stage In also lists the attribute names
  it received on its `Attributes` output, so a graph can discover them. Get
  emits native values (numbers, integers, booleans, texts, vectors, colours;
  compound types flattened) and reports Blender's own type names (**Float**,
  **Boolean**, **4x4 Matrix**, …), Set infers the type from the values and the
  domain from the element count (or takes an explicit Domain).
- **The attribute store has console coverage.** `GhStackAttrTests.exe` (built by
  `grasshopper/build/build.sh`, run by `scripts/test-gha`) pins mixed types
  keeping their own types, every wire type surviving attach → collect
  byte-exact, prefix names like `test`/`test2` staying distinct, and the labels
  matching Blender's vocabulary.
- **`i32` wire dtype** for Blender's signed `INT` attribute type; the codec, the
  canonical dtypes and both fixture suites cover it.
- **A new fixture**, `response-attributes`, pins `i32`, `f32`, `u8` and the
  STRING offsets section through both codecs (eleven fixtures total).
- **Instances travel as blocks, both ways.** Blender's instanced geometry
  crosses as a definition table (`definitions`, `idef.<i>.*` groups and the
  `inst.ref_def` / `inst.transforms` rows, protocol §5.2). Stage In builds each
  definition as a **named graph-side block** - the route Grasshopper's own Model
  Block Definition/Instance components use - so nothing is written to the
  document at solve time; Rhino materializes the blocks when the user bakes and
  reuses them, nested blocks included. Stage Out turns the graph's
  `GH_InstanceReference` items back into the same table and rows, reading
  definition geometry from the paired definition (or the document, for a
  reference that names one). On the Blender side each definition becomes a
  hidden prototype collection instanced through `Instance on Points`, driven by
  a per-definition point cloud carrying position, rotation and scale; nested
  placements instance the child's prototype chain at the parent's placement
  points, so a child placed at many nested rows costs one instance per
  placement, never baked copies, and moving a placement updates the drawing
  without rebuilding the graph. A shear the point-cloud channel cannot carry is
  applied lossily and logged.
- **Spike S9** (`spikes/s9/`): the user-dictionary and block checks that the
  attributes and instances designs rest on, run inside Rhino through the spike
  `.gha` (`check=s9`). **All rounds passed 2026-10-16** (`spikes/results/s9.txt`):
  the attribute store survives duplication, transforms, goo duplication and bake
  for every geometry kind. Blocks: a graph-side definition needs a **Name** to
  be valid - named, it previews and bakes with no document write, nested blocks
  included, and repeated bakes materialize the blocks once. The rounds caught
  two product bugs (definition attributes attached after the document copy was
  taken; a block-instance `ModelObject` refusing the geometry cast) and a probe
  bug (a matrix written in the wrong layout).

### Fixed

- **Attribute noise no longer makes an idle scene churn.** Blender evaluates
  modifier-generated attribute data (a Bevel's UVs, for example) with last-bit
  float variation between evaluations. Hashing it verbatim made every evaluation
  look like an edit, so the engine re-requested and re-applied forever. The
  prefix memo now treats a re-read that differs only in f32 attribute payloads
  within float noise as the same prefix; user-sized edits, topology, positions,
  colors and creases stay exact.

### Changed

- **Your scene stays yours.** Helper objects, block definitions and their row
  clouds now live in a dedicated `GH Stage` scene instead of your own scene, so
  the outliner and scene graph show only your data. Sessions saved before the
  move are migrated on first use; drawing and renders are unaffected.
- **Stage In has one geometry output.** `Geometry` is now a generic list that
  carries everything Blender sent, in order: mesh, SubD cage, curves, point
  cloud. The separate `Curves`, `Points`, and `SubD` outputs are gone; wires
  from them are dropped when an older document loads (re-wire from `Geometry`).
- **Points arrive as one point cloud per stage** (the geometry that can carry
  point colours and attributes). New **Point Cloud Points** component explodes
  it into a point list; Stage Out accepts both the cloud and individual points.

## [0.1.3] - 2026-10-15

Geometry that a stage reads through a node graph now follows it, and the prefix
memo follows Blender's depsgraph instead of a description of what a prefix reads.

### Fixed

- **Geometry a node graph references now reaches Grasshopper.** A prefix that
  reads another object - an Object Info node, a modifier input of type Object or
  Collection - kept sending the geometry from before that object moved: the stage
  looked stuck, and only Push, a frame change or a file reload shook it loose.
- **A slider on a prefix Geometry Nodes modifier reaches Grasshopper.** Its stored
  group input values are ID properties rather than RNA, so the revision could not
  see them move.
- **Push clears the memoized prefix along with the frame cache.** The manual
  recovery dropped the cached frames but kept serving the geometry from before the
  change, so the next request produced the same output again.
- **The panel reports the port the server is bound to**, and restarting on another
  port no longer leaves a stale "server stopped" error behind a running server.

### Changed

- **The prefix memo is invalidated by Blender's depsgraph.** The revision used to
  freeze the values of everything a prefix reads - base geometry, modifier
  settings, node-graph wiring, referenced objects, shape keys - and compare them
  on every pass. A frozen value cannot follow a reference, which is why each of
  the three fixes above was possible to miss; now what Blender tags is what
  retires the memo, so the class of failure is gone rather than the instances.
  Measured on a 50k-triangle prefix: a memo hit costs 0.010 ms where it cost
  8.1 ms, and a stage at the head of the stack - which had no memo at all - 0.006
  ms where it re-read its base on every pass.
- **Reactions are immediate.** The engine runs at its fast cadence for a second
  after an edit, a response or a frame change instead of waiting up to an idle
  interval, so playback fills frames as each answer arrives. A quiet scene still
  idles.
- **The Diagnostics panel reports how long a stage has been waiting**, past a
  second - the shape a sync fault takes when nothing else is visible.
- **A saved port is the port the server binds.** The preferences class registered
  after the engine, so the server started before the port was known and silently
  used the default.
- **The plugin writes frames under a lock**, so a keepalive pong can no longer
  interleave with a large frame and corrupt the connection, and the server's
  keepalive is explicit (5 s ping, 20 s timeout) rather than the library defaults.

## [0.1.2] - 2026-10-12

Third release: the simulation-style frame cache, mid-stack prefix evaluation, and
a hardening pass over the plugin and the decode boundary.

### Added

- Simulation-style frame cache (ADR 0008, supersedes the planned bake operator):
  - Frames are stored on disk under the data root (`~/.local/share/gh-stack/`,
    configurable) as the raw protocol frame plus a sidecar, keyed by request ID.
    Because a keyframed parameter produces a different request ID per frame,
    the content-addressed response store *is* the frame cache: frames fill as
    you play and scrub, replay in any order, and need no bake setup or frame
    range.
  - A per-stage generation resets the stage's frames when Grasshopper sends
    something that invalidates them: the same request answered with a different
    output hash, a changed schema, a reconnect with a different document, or
    Push. A re-opened session reuses frames whose generation and definition
    fingerprint still match.
  - Cached frames replay with Grasshopper closed (renders use the cache).
    Uncached frames keep the last good output; an answer for a frame the
    scene has moved past is cached, never displayed.
  - The memory cache is bounded by the same cache size limit (256 MB default)
    and falls back to the disk store.
  - Preferences: data root and cache size limit.
- Idle stability: engine writes are change-gated (modifier visibility, stage
  state/warnings, helper flags), a no-op response neither applies nor tags, and
  the evaluated prefix is memoized against a revision (base geometry, modifier
  settings, referenced objects, upstream outputs, shape keys) so an unchanged
  pass never re-clones the object. Cycles can accumulate viewport samples while
  the scene is idle. Measured prefix evaluation: 1.1 ms memo hit vs 5.3 ms clone
  at 10k triangles, 8.3 ms vs 56.1 ms at 100k.
- Layer B coverage for the cache: progressive fill, replay with Grasshopper
  closed, GH-side and schema resets, document-change resets, quiet no-op and
  idle behavior, eviction, and uncached-frame behavior (15 tests). `fake_gh`
  gained `--gh-edit-after`, `--schema-after`, `--echo-after`, and `--doc`.
- Layer A coverage for the disk store: write/load round trip, scan, stale
  sidecar cleanup, generation/fingerprint validity, prune, and file deletion on
  eviction (10 tests).
- Mid-stack composition: a stage's input is the stack prefix before its own
  modifier, evaluated on a clone, so native modifiers and earlier GH stages
  compose in either order (`GH → GN → GH`). A waiting stage pauses the ones
  after it, so no stage runs on a stale prefix. Layer B covers a two-stage chain
  with modifiers between, curve and point-cloud prefixes, and the quiet steady
  state (54 headless tests; prefix evaluation 4.3 ms at 10k triangles, 50.9 ms
  at 100k).
- Reconnect resends: a GH client that says `hello` makes Blender re-send the
  current request for every waiting stage (a request sent while the client was
  away is lost), and an `unknown_ref` answer makes Blender resend the geometry
  in full (protocol §8.8 and §4.3). Error responses are no longer cached as
  results.
- Deployment discipline and test tooling for the plugin (which has no automated
  layer of its own):
  - `scripts/check-deployed` compares the deployed `GhStack.gha` (sha256) against
    the last build, so a stale copy is visible before it costs a debugging
    session; `scripts/test-gha` prints the warning, and the README's install
    section says a build is not live until the copy *and* a Rhino restart have
    happened.
  - `fake_gh --fail-after N` answers response N with `gh_solve_failed`;
    `--coalesce` models the plugin's collapsed `ScheduleSolution` solves - only
    the newest request of a solve window is answered, and the report counts the
    dropped ones as `dropped`.

### Fixed

- **A failed `Stage Out` now answers immediately** instead of leaving Blender to
  wait out the 30 s timeout: the component enqueues the protocol's error response
  (`gh_solve_failed`, empty hash, zeroed counts) when nothing was sent, and
  records the slot status under the same lock the retry path reads. The engine's
  error branch also no longer re-sends on the same tick - a solve that just
  failed fails again, so retries now follow protocol §7 (next change or Push).
  Layer B pins both halves of that behavior (`SolveFailureTests`), with
  `fake_gh --fail-after` and the negative control in the commit.
- **The plugin's outbox can no longer jam or grow without bound.** A failed send
  dequeued nothing, so that frame stayed at the head and every later frame queued
  behind it forever; the queue had no cap and was never cleared on disconnect, so
  a stalled link accumulated a frame per solve and delivered the backlog on
  reconnect. `SendFrames` now dequeues before sending, `Enqueue` keeps the queue
  under 64 MB (oldest first, never the newest), and a disconnect clears it.
- **A malformed frame can no longer tear down a healthy connection.** Every
  malformed path in the C# JSON parser raises `JsonException` (`\uZZZZ`, `1.2.3`,
  `1e`), `ReceiveLoop` has a last-resort catch that notes and continues, a
  non-numeric `v` is a `proto_mismatch` instead of a converter crash (`"2"` is
  rejected as in Python), and `Decode` rejects unknown dtypes and nameless
  sections exactly as the Python codec does. The console suite gained a
  `decoder-boundary` group; against the old code it reports six problems.
- **Edits inside nested node groups now invalidate the prefix memo.** The
  signature walked only the group's top level, so a prefix modifier built as
  `Outer → Inner` kept serving the geometry from before an edit inside `Inner`.
  The walk is now recursive over every node with a `node_tree` (Blender exposes
  one exactly on the group node types), identity-keyed so a recursive group
  cannot loop, and depth-capped in a way that disables the memo rather than
  truncating the signature silently. Layer B builds the nested case and fails
  with the old walk (negative control).

- **A prefix modifier that reads scene time produced the same geometry for every
  frame**, so the frame cache answered every frame with the first frame's result
  and the stage never moved on the timeline. `_prefix_revision` enumerates what
  the evaluated prefix depends on, and the frame was not in that list: a Scene
  Time node - like a simulation zone or a driver expression - is read at solve
  time rather than stored on the modifier, so the revision (modifier properties,
  node-graph wiring, base geometry, upstream outputs, shape keys) was
  byte-identical across frames and the prefix memo returned the first evaluation.
  The geometry hash never moved, so the request ID never moved, so the cache
  answered every frame from one entry and Grasshopper was never asked again.
  The revision now includes `scene.frame_float`, and its docstring states the
  invariant it has to hold: **every input the evaluated prefix reads belongs in
  that list**. Measured before the fix: a prefix offset by 1.0 at frame 24 still
  served the frame-1 geometry and the request ID was unchanged. Layer B covers a
  time-driven prefix (3 tests); with the one line removed, all three fail, which
  is the negative control for exactly this bug.
- Two holes in the same memo. It was keyed by object *name*, so an object could
  inherit what a different object of that name had evaluated; it is keyed by
  object identity now (`as_pointer()`, which holds no reference). And the prefix
  memo's revision read the whole base mesh on every pass, not only on a clone, so
  a *memo hit* cost 8.7 ms at 50k triangles against 45 ms for the clone - see
  P4-1 in the 0.3.x review record.
- `register()` cleared only the disk stores, so a decoded frame, an evaluated
  prefix, a pending request and the counters all survived a disable/enable. All
  four are cleared now, so a session starts with nothing it did not evaluate.
- Playback did not evaluate most frames, so it never got smoother. Only one
  request could be in flight per stage and a frame that arrived while it was in
  flight was not requested at all, so a pass over a range evaluated a fraction of
  it (measured: 3 of 10 frames). Each frame is now evaluated on demand: **one
  evaluation at a time**, and the frame the playhead is on is requested on the
  first pass after an answer lands. Frames merely passed over are **not queued**
  see the entry below for why - but every answer is stored, so a frame evaluated
  once is free afterwards. Measured over 24 frames scrubbed at 20 fps: 3 requests
  at a 400 ms round trip and 2 at 800 ms, against one per frame before, with the
  frame the playhead stops on always evaluated. A `stage.rid` regression from the
  same work is fixed with it: it was written on every pass rather than when a
  request went out, so a reply still in flight stopped matching the stage and was
  discarded. Layer B covers one-at-a-time and replay (4 tests).
- Asking for every frame the playhead passes over queued a backlog at the client.
  The engine briefly requested each frame as it arrived, abandoning the request in
  hand; Grasshopper solves on one thread in arrival order, so scrubbing handed it
  a queue of frames the user had already moved past and it stopped responding
  until the queue drained. A frame that arrives while an answer is outstanding is
  not requested now: the stage waits, and asks for whatever frame the playhead is
  on once the answer lands. A cached frame never reaches that gate, so a replay is
  not throttled by an outstanding request.
- **A cached frame answered while a request was in flight cleared that request's
  bookkeeping**, so the next pass saw an open gate and sent a second request: the
  one-at-a-time guarantee was not actually held. Measured with the engine's send
  and response paths instrumented while scrubbing over a mix of cached and
  uncached frames: **a peak of two requests in flight**, and 11 requests where 7
  do the same work. That is the backlog above returning by another route, and,
  because the plugin coalesces its solves, it can answer a request the engine has
  stopped waiting for - which left a stage looking stuck until a manual Push. The
  in-flight entry now survives a cache hit and is cleared only when the answer
  arrives, when the timeout gives up on it, or on an explicit reset (Push, a
  client `hello`, a load). Layer B covers the invariant directly
  (`OneRequestOutstandingTests`) and fails with the one line restored.
- A request that was never delivered stalled the stage for a whole timeout. With
  no client socket to carry it, `GhServer.send` dropped the frame silently while
  the engine recorded it as pending, so the stage waited for an answer nobody had
  been asked for - and the retry was gated on that same entry. `send` now reports
  whether a client received the frame, the engine leaves the stage `disconnected`
  instead of pending, and `bridge.state["clients"]` exposes the socket count.
- Reopened files could end up with no geometry and no visible error. A stage
  keeps its geometry hash in the `.blend`, so the first request after a load was
  a `ref` - for geometry the client may no longer hold. The plugin read
  `geom.mode` and then ignored it, so an unservable `ref` was dropped without a
  reply: Blender waited out its timeout, retried with another `ref`, and looped
  forever. Both sides are fixed:
  - A load, and a `hello`, now clear the geometry hash, so the next request goes
    out in full - the rule protocol §8.8 already states for the first request
    after a connection.
  - The plugin tracks the hash its sections belong to and answers `unknown_ref`
    (protocol §4.3) for a `ref` it cannot serve, so Blender resends in full
    instead of hanging.
  - Blender now handles the standalone `error` message (protocol §4.6), which it
    previously ignored entirely - only the error-status response shape was
    handled, so a spec-shaped refusal passed unnoticed.
  - A request that does time out no longer retries the same `ref`: it is retried
    in full, and the failure stays visible instead of being overwritten by the
    next pass's `waiting` state.
  - `fake_gh` gained `--forget-after` and `--refusal` (both shapes) and now
    reports `refusals`. Layer B covers the recovery through the error message and
    through the error response (2 tests).
- `_handle_response` returned from inside its loop over objects, so a response
  for one stack ended the pass for every other stack sharing that stage key: the
  second object never applied the answer. The outcomes are per-stage, so they
  `continue` now.
- Reopened files: opening a `.blend` (File → Open, Open Recent, Revert, or
  Blender started with a file) cleared the engine's timer and app handlers,
  because Blender only preserves persistent ones. After any load the add-on
  went silent and never talked to Grasshopper again. The timer and handlers are
  persistent now, and a load behaves like a reconnect: stages saved mid-request
  are reset and every stack is evaluated against the cache and Grasshopper
  without waiting for an edit. Layer B covers the save/open ordering where
  Grasshopper connected before the file was opened (3 tests).

### Changed

- The planned Bake operator is dropped (ADR 0008): the frame cache fills as you
  play and scrub, and Push now also resets the stage's cached frames.
- A cached frame that is already applied is a complete no-op: no scene writes,
  no depsgraph tag.

## [0.1.1] - 2026-10-12

Second release: all geometry kinds, exact curves, and a real Blender extension.

### Added

- Blender extension packaging (S8): `blender_manifest.toml` with the network
  permission and the official pure-Python `websockets` wheel,
  `scripts/build-extension`, `scripts/install-extension`, and
  `scripts/test-extension` (installs into a throwaway config and round-trips
  against `tools/fake_gh`). The development symlink install stays and falls
  back to `vendor/`.
- Curves, points, and SubD flow through a stage in both directions:
  - `Stage In` outputs `Curves`, `Points`, and `SubD` alongside the mesh.
  - `Stage Out` takes one generic `Geometry` input (mesh, curve, point, SubD,
    or Brep) and converts it to protocol sections. All curve goos are accepted
    (`GH_Circle`, `GH_Arc`, `GH_Line`, `GH_Rectangle`, `GH_Curve`, custom goos).
  - SubD cages carry edge-crease tags; fractional values are rounded to the
    nearest tag with a warning, and the semi-sharp/vertex-crease limitation is
    reported on every SubD stage (D2).
  - Curves are exact by construction: `MakePiecewiseBezier` splits them into
    single rational Bezier spans (weights kept), each of which Blender holds
    exactly as a NURBS spline. Circles, ellipses, and arcs of any angle come
    back exactly; only curves the decomposition cannot carry (degree above 5,
    periodic) are fitted and warned (D3).
  - Breps and surfaces are meshed on the way out, warned once per stage.
  - Blender mesh stacks can be flagged as SubD cages (`Base is a SubD cage`);
    Blender surface objects are meshed on the way in.
- Response warnings are shown in the stage panel; the stage record keeps them
  across ticks.
- Layer B coverage for curve, point, SubD, and mixed-geometry responses
  (42 headless tests).

### Fixed

- WebSocket control frames: the client answers pings and skips pongs, so
  Blender's 2 s keepalive no longer arrives as a bogus protocol frame
  ("header length over the cap") and the connection no longer drops.
- Rational curves: Rhino stores homogeneous control points while the wire (and
  Blender) carry Euclidean coordinates plus a weight. Mixing the two distorted
  every rational curve - arcs and ellipses arrived as parabolas. Both
  directions convert explicitly now.

## [0.1.0] - 2026-10-12

First public release: a working demo of the Blender ↔ Grasshopper loop.

### Added

- Protocol v1: frame codec, hashing, request rules, and cache index in both
  Python and C#, verified against ten shared golden fixtures
  (`protocol/fixtures/`).
- Blender add-on (`blender/gh_stack/`): WebSocket server on a background
  thread, stack engine with states, timeouts, latest-wins requests and an
  in-memory cache; hidden helper objects; one Geometry Nodes modifier per
  stage; N-panel with stage rows, copyable keys, diagnostics, and a
  connection status.
- Parameters: float, int, bool, vector3, colour, value list, and text, with
  ranges, a value-list dropdown, keyframes, and drivers. Values are custom
  properties, so Blender's own animation and undo apply.
- Grasshopper plugin (`GhStack.gha`): Stage In, Stage Out, and Param
  components with a background WebSocket client, reconnect with backoff, and
  runtime messages only (no dialogs).
- Demo v0, documented in `DEMO.md`: Cube → Stage In → Scale → Stage Out, with
  a Param on the factor.
- Test suites: layer A (pure core), layer B (Blender headless against
  `tools/fake_gh`), layer C (C# codec and conversions under wine on Linux).
- CI running the pure-core tests on every push.

### Known limitations

- Meshes only. Curves, points, and SubD have verified conversion primitives
  (spike S4) but are not wired through the components and engine yet.
- A stage always reads the stack's base mesh; mid-stack composition
  (`GH → GN → GH`) is not evaluated as a prefix yet.
- In-memory cache only: no bake, freeze, preview, or orphan list yet.
- Install is a symlink script; no packaged Blender extension yet.

[0.1.0]: https://github.com/miscasquel/gh-blender-stack/releases/tag/v0.1.0
[0.1.1]: https://github.com/miscasquel/gh-blender-stack/releases/tag/v0.1.1
[0.1.2]: https://github.com/miscasquel/gh-blender-stack/releases/tag/v0.1.2
[0.1.3]: https://github.com/miscasquel/gh-blender-stack/releases/tag/v0.1.3
[0.2.0]: https://github.com/miscasquel/gh-blender-stack/releases/tag/v0.2.0
[0.2.1]: https://github.com/miscasquel/gh-blender-stack/releases/tag/v0.2.1
[0.2.2]: https://github.com/miscasquel/gh-blender-stack/releases/tag/v0.2.2
[0.3.0]: https://github.com/miscasquel/gh-blender-stack/releases/tag/v0.3.0
[0.3.1]: https://github.com/miscasquel/gh-blender-stack/releases/tag/v0.3.1
[0.4.0]: https://github.com/miscasquel/gh-blender-stack/releases/tag/v0.4.0
[0.4.1]: https://github.com/miscasquel/gh-blender-stack/releases/tag/v0.4.1
