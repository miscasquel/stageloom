# Known issues

**Status:** current working tree, 0.8.1 plus the post-release T12 batch-write
change. Confirmed against HEAD `18d22c2` on 2026-12-16; the loaded-duplicate,
same-hash channel, partial-apply, zero-radius, and bind-error failures were also
reproduced headlessly.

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

### High

#### 1. Non-finite Param bounds can break publication

A `NaN` or infinity wired into a Param's **Min**, **Max**, or **Step** is not
validated. Canonical JSON rejects it, but the sender thread has no exception
boundary around publication. Publishing can stop; depending on the host's
unhandled-exception policy, Rhino may terminate.

**Workaround:** keep Param bounds and step finite. Use a finite Number value or
clear the optional bound. After a failure, correct the value and reconnect if
publication does not recover.

#### 2. Resolving a loaded duplicate can delete another stage's output

Loaded duplicates share a stack identity. Resolving one claimant removes
plumbing under the old key, which can delete helpers and definition data still
used by the other claimant. If the surviving stage is frozen, its displayed
output can stay empty because it will not request a replacement.

**Workaround:** before resolving a duplicate, save the file, unfreeze every
affected stage, and keep a baked copy if the output matters. Resolve only after
the surviving stages can run live again, then Pull or let them re-answer.

#### 3. Multiple Grasshopper clients are not isolated

The Blender server broadcasts every frame to every connected socket and keeps
one global document/capability state. Multiple Rhino/Grasshopper clients are
outside the supported scope, but the server does not refuse a second client.
Two clients can receive the same request and both answers can be applied;
capability and document state are last-writer-wins. A late standalone error
frame can also overwrite a successfully applied stage state.

**Workaround:** connect one Grasshopper client at a time. Close other Rhino
instances or other documents that run Stageloom before starting a session.

---

### Medium

#### 4. A request arriving during a solve can replace that solve's inputs

Only the answer RID is pinned for a solve. A newer request can replace the
slot's parameters and held frame while the current solve is still running.
Components that have not yet read their inputs can consume the newer request
while the answer is labelled as the older one. Stateful definitions may advance
more than once for one Blender frame.

**Workaround:** avoid editing parameters, scrubbing, or changing frame while a
slow stateful solve is running. Use **Play Every Frame** where frame correctness
matters.

#### 5. A disabled Stage Out is still advertised as present

`hello` reports `has_stage_out` from component presence, not from the Stage Out
**Enabled** value. The protocol currently defines the field by presence, but a
disabled Stage Out sends no answer, so Blender still treats the stage as two-way
and waits for an answer that will not arrive.

**Workaround:** leave the Stage Out enabled and disable the Blender stage
modifier when you want to stop updates. If the Stage Out must stay disabled,
also disable or freeze the Blender stage.

#### 6. A send-side failure may leave the link falsely connected

If a socket write fails while reads remain blocked, that frame is dropped and
response delivery stops, but the connection is not torn down and the sender
thread keeps running. The UI can show connected while no responses are
delivered.

**Workaround:** if a stage stalls while the link looks connected, stop and start
the server/link, or restart the Rhino/Grasshopper connection.

#### 7. A refused `ref` keeps the old frame answerable

When Grasshopper cannot serve a `ref`, it keeps the old frame and records the
refused RID. A later user or dependent solve can answer that old geometry under
the refused RID.

**Workaround:** wait for the automatic full resend to complete before editing or
forcing a solve. If output looks stale after an `unknown_ref`, Push/Pull the
stage or change an input to force a fresh full request.

#### 8. Native point-cloud colours are lost on Stage Out

Stage In creates a coloured point cloud, but Stage Out flattens it to bare
points and emits only positions. Generic named attributes on the cloud still
travel; the native colour channel does not.

**Workaround:** store colour as a named generic attribute instead of relying on
the native point colour channel when the graph returns point clouds.

#### 9. Same-hash repair does not restore deleted channels

A repeated response with the same output hash repairs missing geometry and the
node group, but not an attribute, native colour, crease channel, or instance
row-cloud channel (rotation, scale, or child) deleted while the geometry still
exists.

**Workaround:** force a changed output, or recreate the affected helper/stage.
A plain Pull with an unchanged output hash will not repair channel-only loss.

#### 10. Play Every Frame can skip an outstanding same-frame answer

The playback gate clears the pending entry but keeps the saved RID and frame. If
the request was already sent for the current frame, the pass can treat the frame
as unchanged and advance without waiting for the answer. The late answer may
still apply afterwards.

**Workaround:** stop playback until the current solve settles. If a frame looks
one step behind, scrub away and back or Push/Pull the stage.

#### 11. Cross-object Bake/playback order is not topological

Within one stack, stages follow modifier order. Across objects, the per-frame
gate follows the internal object index, not the dependency graph. A consumer
created before its source can use the source's previous-frame output during Play
Every Frame or Bake.

Bake's freeze set is derived from the dependency walk and its post-bake
dependent trigger is topologically ordered, but the per-frame gate still visits
every stack in the scene. An unrelated disconnected or unbound two-way stage
increments the global failure count and causes the completed native bake to be
rolled back.

**Workaround:** create upstream stack objects before their downstream consumers.
Before Bake, freeze or disable unrelated stages and ensure every upstream stage
is settled.

#### 12. Transport memory limits are enforced after buffering

The Blender WebSocket server accepts messages without a library-level size cap,
then applies the 512 MiB codec cap after the full message has been buffered.
Decoded sections become Python tuples and the incoming queue is unbounded. A
trusted local process can exhaust Blender memory. The server listens on
loopback only.

**Workaround:** connect only trusted local clients. Do not run Stageloom while
an untrusted local process can connect to the configured port.

#### 13. Blender-side semantic validation is weaker than the C# side

Blender validates section names and byte counts, but not every protocol-required
dtype, attribute descriptor count/component value, or instance row pairing.
Geometry dtypes are coerced with NumPy where C# rejects mismatches; malformed
attribute descriptors are written where C# notes and skips them; mismatched
instance row pairs are truncated to the shorter side where C# drops all rows. A
malformed or buggy peer can therefore be silently coerced or partially applied
instead of being reported.

**Workaround:** use the shipped Grasshopper plugin. Treat third-party or scripted
protocol peers as untrusted and validate their output before use.

#### 14. Response application is not fully atomic

Definition namespaces, descriptors, and row targets are prevalidated, but
geometry, colour, crease, point, and attribute writes are not transactional. A
failure in a later group can leave earlier helpers or definitions updated, and
definitions removed earlier in the apply are not restored.

**Workaround:** save before applying sensitive or third-party output. If a
response fails mid-apply, Push/Pull or reopen the file to restore a consistent
state.

#### 15. All-zero point radii reset to Blender's default

`pts.radii` is omitted when every radius is zero. The receiver treats absent
radii as "use the default", so authored zero radii return as `0.01`.

**Workaround:** use a non-zero radius, or carry the intended radius as a named
attribute.

#### 16. Large float attribute changes can be missed by the prefix memo

Generic `f32` attribute sections are compared with a relative tolerance. At
large magnitudes, a real change can compare equal to the previous value and no
new request is sent. NaN-to-NaN also compares equal.

**Workaround:** Push the stage, change another input, or keep large-valued
animated attributes away from tiny relative deltas.

#### 17. Bind failures are reported as a normal stop

When the configured port is already in use, the specific "cannot listen" error
is overwritten by "server stopped". The Start action can also return before the
bind result is known.

**Workaround:** check the port (`ss -ltnp 'sport = :59130'` on Linux), close the
other Blender/add-on instance, or choose a different port on both sides.

---

### Low

- **C# `FLOAT_COLOR` colour space needs a decision.** Grasshopper colours are
  written as direct 0–1 values. The native colour channel converts between sRGB
  and Blender scene-linear, but generic `FLOAT_COLOR` values do not, and the
  protocol does not specify which behaviour is intended.
- **The active CORNER colour attribute is folded to per-vertex colours.** The
  last loop for each vertex wins. This is documented and tested; use a named
  generic attribute if per-corner variation is required.
- **A namespaced section with a leading-zero definition index is accepted by
  Blender's definition parser but normalized by the hashing helpers.** Hash
  lookup can then miss the canonical name, and C# rejects the non-canonical
  token when planning instances. Avoid hand-authored `idef.00.*` names.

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
- Multiple Grasshopper documents answering one stage key are out of scope.
- Returning curve attributes to Blender is out of scope because the legacy
  Curve helper cannot store them.
- SubD semi-sharp and vertex creases are not carried.
- Grasshopper 2 and Rhino on macOS are not supported through 1.0.
- Native Windows/Rhino acceptance is recorded informally, not as a formal
  parity matrix. Native Rhino geometry/instance checks still skip under Wine.
- C# 5/Mono and the hand-written WebSocket/JSON transport remain through 1.0.

---

## Tooling and test gaps

- **`scripts/bench-gha` does not compile.** It omits
  `grasshopper/src/core/ProtocolTables.generated.cs`; `Frame.cs` references
  `ProtocolTables`.
- **The C# fixture runner can pass silently.** Fixture directories missing
  `frame.bin` or `expect.json` are skipped, and typed-accessor failures are added
  after `Report()` so they are never counted.
- **Baseline validation is weaker than documented.** One-run baselines, missing
  ungated metrics, and inconsistent stored statistics are accepted.
- **The default test port is not isolated.** Enabling the add-on starts the
  server on the default `59130`. If another Blender instance owns that port, the
  failed worker exits through the server-stop path and clears the simulated
  connection state some headless tests rely on.
- **Native Rhino geometry and instance checks skip under Wine.** The C# suites
  print explicit `SKIP native ...` lines.
- **C# and `.gha` reproducibility are local-only.** CI explicitly skips them and
  makes no C# coverage claim.
- **CI tests Blender 5.3 only**, while the add-on declares Blender 5.2 as its
  compatibility floor.
- **`docs/code-health.md` is stale.** Regenerate with `scripts/code-health`.
- **`fake_gh` exits 0 when it fails to connect.** `main()` returns 1, but the
  return value is not passed to `SystemExit`.
- **The current `dist/` zip does not match the documented v0.8.1 release hash.**
  This is a working-tree rebuild after T12, not evidence that the published
  GitHub asset is wrong. `dist/` is ignored by Git.
- **Extension packaging includes untracked files under `blender/stageloom`.**
  Only caches and native/archive files are rejected; release builds should start
  from a clean or allow-listed tree.

---

## Fixed issues

Recent releases have fixed the Clear Bake deleted-stack crash, whole-object
deletion session-state leak, runtime duplicate-key splitting, stale-answer
application, bake-token release, and the large instance/crease write path. The
open duplicate-resolution issue above is a separate loaded-conflict case. See
[CHANGELOG.md](CHANGELOG.md).
