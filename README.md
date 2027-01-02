# Stageloom

Drive Grasshopper definitions from Blender as stackable modifiers, next to
native Geometry Nodes modifiers, in one visible object per stack. Geometry and
parameters flow through the stack, so parameters can be keyframed, driven, and
played back.

[![Release](https://img.shields.io/github/v/release/miscasquel/stageloom)](https://github.com/miscasquel/stageloom/releases/latest)
[![Licence](https://img.shields.io/github/license/miscasquel/stageloom)](LICENSE)
[![Tests](https://github.com/miscasquel/stageloom/actions/workflows/tests.yml/badge.svg)](https://github.com/miscasquel/stageloom/actions/workflows/tests.yml)

<!-- Hero image. Drop docs/assets/hero.png in the repository and uncomment.
<img src="docs/assets/hero.png" alt="A Blender object driven by a Grasshopper definition, shown as a Stageloom stage in its modifier stack" width="100%">
-->

```mermaid
flowchart LR
    subgraph Blender["Blender"]
        Obj["Cube<br/>Stageloom · Demo (stage)<br/>Bevel (native, optional)"]
    end
    subgraph GH["Rhino 9 / Grasshopper"]
        direction LR
        SI["Stage In"] --> Scale["Scale"] --> SO["Stage Out"]
        Param["Param"] --> Scale
    end
    Obj <-->|"WebSocket · 127.0.0.1:59130"| GH
```

**0.9.1 is the current release, a correctness patch on the 0.9.0 release
candidate for 1.0.** It carries the full v1 feature scope: meshes, curves,
point clouds, SubD cages and Brep outputs (meshed, warned) driven by a real
Grasshopper definition; named attributes and Grasshopper blocks (instances,
including nested and multi-part definitions) travelling both ways; parameters
you can edit and keyframe in Blender; packaged as a Blender extension plus a
Grasshopper plugin. 0.9.0 froze protocol v1, added the add-on/plugin version
handshake and Grasshopper component `Read()` migration, made the stage name
the Grasshopper key with compact stage cards, and moved the SubD cage toggle
to each stage. 0.9.1 fixes concave n-gon tessellation, invalid-mesh carrying
and nested block collection hierarchy, with no protocol, fixture or `.blend`
change. It remains published for testing on the native Windows/Rhino route so
the 1.0 acceptance matrix can be recorded. [DEMO.md](DEMO.md) walks through the
loop.

## What works today

- **The loop.** Geometry goes to Grasshopper, a definition runs, the result comes
  back and shows through a modifier in the stack. Base-geometry edits flow on the
  next tick; no buttons.
- **Stacks.** Native modifiers and GH stages compose in either order: a stage
  sees everything before its own modifier in the stack, so `GH → GN → GH` chains
  evaluate as a prefix, and a waiting stage pauses the ones after it. A stage's
  name is its Grasshopper key: new stages default to `stage.000`, `stage.001`,
  and so on, and the inline name field edits the key, modifier name, parameter
  paths, keyframes and drivers together. Duplicating a stack object copies the
  name; two stages with the same name are a visible `conflict` with an error
  warning on the card, and neither sends or applies until one is renamed or
  **Resolve duplicate name** gives it the next free default in Diagnostics.
  Existing `.blend` stages keep their old key as the name so existing
  Grasshopper definitions continue to match.
- **Geometry kinds.** Meshes (n-gons and vertex colours), curves (poly, Bezier,
  NURBS, circles, ellipses, arcs), point clouds, SubD control cages with
  edge-crease tags, and Breps/surfaces (meshed on the way out, lossy). Each
  mesh stage has its own SubD toggle in the stage card header (the Subdivision
  Surface modifier icon), so one stack can mix mesh and SubD-cage stages. Stage
  In delivers everything through one generic `Geometry` output - mesh, SubD
  cage, curves, point cloud, in that order; Stage Out takes any of them on one
  generic input. A Blender surface object cannot hold a stage (it cannot
  take a Geometry Nodes modifier), so convert it to a mesh first. A wire mesh
  (no faces, e.g. a truss line network) travels as one
  two-point curve per loose edge plus a point cloud for vertices with no edge,
  so EDGE attributes stay one-per-curve and POINT attributes stay lists per
  curve; you do not need a `Mesh to Curve` node.
- **Attributes.** Blender's named attributes (floats, ints, booleans, strings,
  vectors, colours, quaternions, matrices - every type, on every mesh domain)
  travel with the geometry: Stage In attaches them to the Rhino geometry and
  lists their names on its `Attributes` output, Stage Out sends back what the
  graph attached. **Get Attribute** and **Store Attribute** read and write them
  in Grasshopper, and with an empty name (or the reserved `stageloom.metadata`
  key) carry the Stageloom object metadata package across native operations.
  The active colour attribute and edge creases keep their native channels
  (vertex colours, SubD tags).
- **Blocks (instances).** Blender's instanced geometry crosses as Grasshopper
  block definitions and instances, built graph-side with no document write;
  nested and multi-part blocks work both ways. On the Blender side each
  definition is drawn through `Instance on Points` - nested placements are true
  instances, one per placement - and all of the helper data lives in a
  dedicated `Stageloom Stage` scene, so your own scene and outliner stay clean.
- **Parameters.** `Param` components declare float, int, bool, vector3, colour,
  value list, and text parameters. Blender draws them in the N-panel with
  independent min/max ranges, a value-list dropdown, keyframe decorators, and
  drivers. A new Param node starts compact with Key, Label and Type;
  **Show all inputs** reveals
  Default, Min, Max, Step, Values and Group, and **Hide unused inputs** removes
  any optional input that has no value and no wire. The parameter list is saved
  with the definition, so the choice sticks.
- **Protocol.** Binary frames with a canonical JSON header; geometry and
  parameters in the same stream. Protocol v1 is frozen for 1.0. `hello` carries
  the plugin's semantic version and `handshake/1`; Blender answers with
  `welcome` and refuses incompatible pairs with `version_mismatch`, warning on
  any accepted version difference. The Python and C# codecs share fourteen
  golden fixtures; the dtype, hash-order, attribute, warning and fixture tables
  are generated from `protocol/sections.json` and checked for drift in CI.
- **Lifecycle.** States (`idle`, `waiting`, `ok`, `error`, `disconnected`,
  `disabled`, `frozen`, `unbound`, `conflict`), timeouts, latest-wins requests,
  and reconnect with backoff. `disabled`/`frozen`/`conflict` follow the stage's
  flags and key ownership rather than ad-hoc writes. The stage's modifier is its
  lifecycle: its toggles enable and disable it, deleting it removes the stage,
  Pull refreshes it once, Freeze parks it. With nothing selected, the panel
  offers **Pause all stages** / **Play all stages** for every Stageloom stage in
  the open file; Play resumes only the stages that button paused, leaving manual
  freezes and bakes untouched. Inspectable from the UI.
- **Live stages.** Every delivered request is a solver step: the stage asks
  again whenever its own inputs or the frame move, one request is outstanding at
  a time, and a late answer for a superseded request is dropped. A disconnected
  stage keeps its last output; there is no custom frame cache to replay.
- **Playback.** In **Play Every Frame**, the playhead waits for each stage's
  output for the frame before advancing; a disconnected stage keeps its last
  output. **Frame Drop** keeps requests latest-wins. A **Sync wait limit**
  preference caps the wait per stage (0 waits until the answer, a disconnect,
  or the ten-minute backstop).
- **Bake.** Each stage group carries a native Geometry Nodes Bake node. **Bake
  stage** steps the scene frame range through the same gate, shows cursor
  progress, bakes only the selected stage, and freezes the stage with every
  upstream stage it depends on (including stages on other objects). It then
  triggers each downstream dependent once, so the dependent sees the baked
  output, and freezes it on that one-frame answer. Only the selected stage has
  per-frame bake data: a dependent that animates and needs offline playback is
  baked in turn. Clear Bake deletes only this stage's bake and unfreezes the
  stages this bake froze (upstream or downstream); another stage's bake and a
  manual freeze are untouched. A packed bake is kept when the `.blend` is saved.

<!-- Screenshots. Drop these files in the repository and uncomment.
<img src="docs/listing/screenshot-1.png" alt="Blender viewport with the Stageloom panel, an ok stage and its parameters" width="49%">
<img src="docs/listing/screenshot-2.png" alt="The Grasshopper canvas: Stage In feeding a definition feeding Stage Out and Param" width="49%">
<img src="docs/listing/screenshot-3.png" alt="The fake_gh stand-in connected to the Stageloom panel, no Rhino needed" width="49%">
-->

## How it fits together

The add-on owns the stage records, the modifier stack and the Blender-side
engine; the plugin owns the Grasshopper document, the per-stage slots and the
solve schedule. The two halves meet only at the loopback WebSocket.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 24, "rankSpacing": 30, "padding": 12, "subGraphTitleMargin": {"top": 6, "bottom": 18}}}}%%
flowchart TB
    subgraph Blender["Blender add-on"]
        Panel["Stageloom N-panel<br/>stage cards, parameters"] --> Engine["Engine<br/>stack pass, playback, bake"]
        Engine --> Stack["Modifier stack<br/>stage groups, helpers"]
        Engine --> CoreB["Python core + WebSocket server<br/>codec, hashing, params<br/>127.0.0.1:59130"]
    end

    subgraph GH["Rhino 9 / Grasshopper plugin"]
        Comps["Stage In, Stage Out, Param<br/>Get/Store Attribute, Connection"] --> Slots["Stage slots + scheduler<br/>StageRegistry, StageSlot,<br/>ProtocolHandler, RequestScheduler"]
        Link["MiniWsClient · LinkConnection"] --> Slots
        Slots --> CoreG["C# core<br/>codec, conversion<br/>attributes, instances"]
    end

    CoreB <-->|"binary frames"| Link
```

Each stage in a stack receives the **prefix** evaluated in front of its own
modifier, so native Geometry Nodes modifiers and Grasshopper stages compose in
any order:

```mermaid
flowchart LR
    Base["Base mesh"] --> S1["Stageloom · stage.000<br/>Grasshopper stage"]
    S1 --> Bevel["Bevel<br/>native modifier"]
    Bevel --> S2["Stageloom · stage.001<br/>Grasshopper stage"]
    S2 --> Out["Evaluated object"]

    S1 -. "request prefix: base mesh" .-> G1["GH stage.000"]
    S2 -. "request prefix: base → stage.000 → Bevel" .-> G2["GH stage.001"]
```

## Install

Download both artifacts from the
[v0.9.1 release](https://github.com/miscasquel/stageloom/releases/tag/v0.9.1).

**1. Blender 5.2 or newer**

1. Download `stageloom-0.9.1.zip`.
2. In Blender, open Preferences > Add-ons and press **Install from Disk**
   (the arrow at the top right), then pick the zip and enable **Stageloom**.
3. Turn **Online Access** on in Preferences > System. The add-on listens on
   localhost, so Blender requires it; with it off the panel says so and nothing
   listens.

**2. Rhino 9 with Grasshopper**

1. Download `Stageloom.gha`.
2. Copy it into your Grasshopper `Libraries` folder
   (`%APPDATA%\Grasshopper\Libraries` on Windows).
3. Restart Rhino. Grasshopper scans that folder only at startup, so the plugin
   is not live until the restart has happened.

**3. Connect**

The Blender server listens on `ws://127.0.0.1:59130/` by default (Stageloom
preferences). In Grasshopper, a **Stageloom Connection** component saves the
port for the whole installation, so Stage In and Stage Out find it on their
own. Then follow [DEMO.md](DEMO.md): one Stage In, one Stage Out, one Param,
and the stage name pasted into their Key inputs.

### Reviewer quick start (no Rhino)

Without Rhino the Blender half still runs and is inspectable: install the
add-on, add a stage, then answer the loop with the bundled stand-in.

1. Install the extension zip and enable **Stageloom**.
2. Enable **Online Access** in Preferences > System.
3. Select an object, open the **Stageloom** sidebar tab and press **Add Stage**.
   The stage reports `disconnected` until something connects.
4. Run the stand-in with the stage name from the panel:

   ```
   python3 tools/fake_gh/fake_gh.py --stage <stage name>
   ```

   It connects like the plugin, echoes the geometry back, and the stage reports
   `ok`. `--report <path>` writes what it received and sent to JSON.

The add-on's logs live in its per-user extension data directory by default; the
**Data root** preference in the add-on settings overrides it.

## Requirements

- Blender 5.2 or newer; 1.0 targets Blender 5.3 (Python 3.13). The add-on
  declares the `network` permission - it listens on localhost - so Blender's
  **Online Access** must be on
  (Preferences > System); with it off the panel says so and nothing listens.
- **Rhino 9 with Grasshopper 1** to run real definitions. Rhino 8 is not a
  supported target from 0.9 onward (0.8.x builds were also run on Rhino 8).
  0.9.1 is the current patch release on the 0.9.0 release candidate published to
  exercise the native Windows 11 + Rhino 9 route; earlier builds were also used
  natively on Windows 11 with Rhino 8 and Rhino 9 by the maintainer and an
  external user. The project's own build and test environment runs Rhino under
  wine on Linux, so the recorded acceptance matrix remains the Linux/wine one
  and 0.9.1 makes no formal native-parity claim. macOS needs testing.
- The Grasshopper half is built from this same repository (`grasshopper/`,
  GPL-3.0-or-later), so no closed component is required.

## What is deliberately not here yet

- Breps and surfaces arrive as meshes (lossy, warned). There is no B-rep on the
  wire. Blender surface objects cannot hold a Stageloom stage;
  convert them to a mesh first. There are some issues with the meshing, and it
  is obviously a lossy conversion. That won't be solved without a proper surface
  kernel inside blender (surface psycho may bridge this gap)
- There is no custom frame cache. Freeze and native **Bake stage** are the
  offline path; a simulation-zone cache remains later R&D. A bake freezes its
  downstream dependents with one frame each; bake an animated dependent in turn
  if it needs offline per-frame data.
- **Clear Bake cannot be undone.** It deletes the stage's native Geometry Nodes
  bake immediately; recreating it means baking the scene range again. The panel
  asks for confirmation before deleting a bake.
- There is no separate Preview operator: a stage's output is its modifier, so
  the viewport and render toggles are the preview switch. Freeze, Pull, Bake
  stage, Clear Bake, Key all and Purge orphans are in the Stageloom panel.

The authoritative roadmap and scope are in [docs/plan.md](docs/plan.md). Open
correctness, reliability and tooling issues, with workarounds, are tracked in
[KNOWN_ISSUES.md](KNOWN_ISSUES.md).

## Endpoint

The two halves talk over one loopback WebSocket; the port must match on both
sides. Nothing outside the machine can connect.

- **Blender.** Preferences > Add-ons > **Stageloom** > **Server port** (default
  59130). The server binds `127.0.0.1` only, and the N-panel shows the full
  `ws://127.0.0.1:<port>/` endpoint it is listening on.
- **Grasshopper.** Add **Stageloom Connection** (Stageloom tab, Settings) to any
  document and set **Port**. It applies immediately and the saved setting is
  global to the whole Rhino/Grasshopper installation, in Grasshopper's app-data
  settings (`%APPDATA%\Grasshopper\Stageloom.xml`, key `endpoint.port`; under
  wine, `<prefix>/drive_c/users/<user>/AppData/Roaming/Grasshopper/Stageloom.xml`),
  not stored as the authoritative endpoint in the `.gh` file. On load the
  component's input is reseeded from that global value. The component does not
  have to stay on the canvas: Stage In and Stage Out read the saved port when
  the plugin loads, so a document containing only those components connects
  after a restart.
- **Development override.** `STAGELOOM_PORT` sets the plugin's port when no
  valid saved port exists. The precedence is saved setting > `STAGELOOM_PORT` >
  59130. This is a convenience for scripts and tests; the Connection component
  is the supported way to configure a normal install.

The add-on itself always reads its port from the **Server port** preference.
Hosts other than `127.0.0.1`/`localhost` are rejected, so neither half can be
pointed at a remote machine.

## Working on it

```
scripts/check-all          # the gate: docs, protocol tables, core, Blender, bench, extension, reproducibility, .gha, C#
scripts/check-all --quick  # inner loop: docs, protocol tables, core and ruff only
scripts/check-protocol-tables # generated tables and fixture inventory are current
scripts/test-core        # layer A: pure Python core, no Blender needed
scripts/test-blender     # layer B: Blender headless, against tools/fake_gh
scripts/test-gha         # layer C: the C# codec and conversion suites under wine
scripts/coverage core    # 90% core floor (coverage.py; additional to the tests)
scripts/coverage engine  # 80% engine/geometry floor inside Blender's Python 3.13
scripts/coverage csharp  # 80% pure C# core floor; local Linux Mono only
scripts/test-extension   # layer D-lite: builds, installs into a throwaway config, round trip
scripts/test-reproducible # builds the extension zip twice and compares the bytes
scripts/test-reproducible-gha # builds the .gha twice plus a copied-tree build and compares
scripts/version          # prints the version from blender_manifest.toml
scripts/bench            # reference performance matrix and its budgets (not a test layer)
scripts/bench-baseline   # 3 sequential runs, best p50/p95 vs the stored 2026-12-31 baseline
scripts/bench-gha        # C# parameter/schema microbenchmark (wine/Mono)
scripts/scale            # T10c: 200 stages / 100k triangles / 10k instances, structural checks
scripts/soak             # T10d: 1-hour churn soak (--quick for a 20 s smoke)
scripts/code-health      # regenerate docs/code-health.md (not a gate)

python3 scripts/make-fixtures   # regenerate protocol/fixtures after a protocol change
```

## Tests

`scripts/check-all` is the local gate: docs, protocol-table drift, core,
Blender headless (plus the offline gate), benchmarks, the installed extension
round trip, the reproducible-zip and `.gha` checks and the C# suites, with
per-step timing. The current tree is checked by 180 core tests, **593** Blender
headless tests, sixteen golden fixtures and the C# suites (passing checks
across the codec fixture runner and eight console suites, plus a fixed-seed
10,000-case frame fuzz; the native Rhino halves skip under wine). The Blender
headless suite also runs deterministic randomized geometry, attribute, instance
and bake-marker round trips, and the 200-stage, 100k-triangle and 10k-instance
scale shapes. The dedicated scale run (`scripts/scale`) records their timings
and peak RSS, and the dedicated soak (`scripts/soak`) ran 10,238 churn cycles in
3,600 s with 0 invariant failures, 30/30 native bakes and 15 reconnects; both
are local/release checks, not part of `scripts/check-all`.
`scripts/check-protocol-tables` (generated tables and fixture inventory),
`scripts/test-core` (standard library only),
`scripts/test-blender` (Blender headless against `tools/fake_gh`),
`scripts/test-gha` (the C# codec against the golden fixtures, the 10,000-case
frame fuzz, plus the conversion, attribute, instance, transport, link,
component and stage suites, under wine), `scripts/test-extension` (installed
extension round trip), `scripts/test-reproducible` (two-build extension zip
comparison) and
`scripts/test-reproducible-gha` (two-build plus copied-tree `.gha`
comparison) are its steps.

Headless runs isolate the add-on's initial server port: the headless runner and
offline gate each pick a free loopback port and export `STAGELOOM_TEST_PORT`,
and preference registration applies that test-only port only while the
preference is still on the production default `59130`. Saved non-default ports
and production runs without the variable keep their normal precedence.

Coverage floors: core **91.84%** (90% floor) and engine/geometry **85.97%**
(80%); the pure C# core floor remains enforced locally by
`scripts/coverage csharp`. The 200-stage/100k-triangle/10k-instance scale run
passes 38/38 structural checks in 3.746 s with a 516.5 MiB peak RSS, and the
one-hour soak completed 10,238 churn cycles with 0 invariant failures and a
clean teardown ([plan.md](docs/plan.md) records both runs).

## CI

CI runs the core layer on Python 3.13 and 3.14, including the protocol-table
and fixture-inventory drift check; the 3.13 leg also enforces the 90% core
coverage floor. A second job installs Blender
5.3 on Ubuntu and runs `scripts/check-all --ci`: docs, protocol-table drift,
ruff, core, Blender headless with the offline gate, the installed-extension
round trip, the baseline-gate self-test and the two-build extension-zip
reproducibility check, then the 80% engine/geometry coverage floor. Coverage is
an additional measurement, not a replacement for the tests; the pure C# core
floor is measured locally with `scripts/coverage csharp` (80% floor,
RhinoCommon files named as exclusions).
The timing benchmark is **not** run in CI: the stored 2026-12-31 best-of-three
baseline is reference-machine-specific, so `scripts/bench-baseline` is a
local/release check and CI makes no performance claim. That job names and skips
the C# and `.gha` reproduction steps because a stock runner has neither wine with
Mono's `csc` nor Rhino 9's managed assemblies; the C# suite and
`scripts/test-reproducible-gha` are local gates (C# 5/Mono,
[ADR 0019](docs/decisions/0019-keep-csharp5-mono.md)). No stock-runner codec job
is claimed. The 1-hour soak and the scale run are local/release checks, not CI
jobs.

## Development

The release path builds from this tree; the development path symlinks it into
Blender instead. `scripts/build-extension` requires a git checkout and stages
only tracked files under `blender/stageloom`, so untracked files and caches
never enter the zip.

```
scripts/build-extension          # builds dist/stageloom-<version>.zip
scripts/install-extension        # installs and enables it in Blender

grasshopper/build/build-gha.sh   # build Stageloom.gha (Rhino 9)
grasshopper/deploy/deploy.sh --dry-run  # print the resolved wine user and path
grasshopper/deploy/deploy.sh     # copy it into the Grasshopper Libraries
```

- **Version source.** `blender_manifest.toml` is the only version literal
  (`scripts/version` prints it), and the build, install and test scripts read
  it through `scripts/version`; `scripts/check-docs` keeps the C# hello string
  and the protocol example in sync.
- **Reproducible artifacts.** The build normalizes the zip (sorted entries,
  fixed `1980-01-01` timestamps and modes), validates the rewritten artifact and
  prints/writes its SHA-256; `scripts/test-reproducible` builds twice and
  asserts the fixed metadata as well as comparing bytes.
  `grasshopper/build/build-gha.sh` passes Mono `csc` `/deterministic`; two
  builds in the tree and one from a copy at a different absolute path are
  byte-identical, checked by `scripts/test-reproducible-gha`.
- **Deploy.** `deploy.sh` finds the Windows user under the wine prefix; if the
  prefix has more than one, set `STAGELOOM_WINE_USER` to the Rhino 9 user.
  `scripts/check-deployed` says whether the copy Grasshopper will load is the
  one you last built. A `.gha` is scanned only when Rhino starts, so a build is
  not live until the copy *and* the restart have both happened.
- **Development install.** `scripts/install-addon` symlinks the working tree
  into Blender's user scripts and unpacks the same declared `websockets` wheel
  beside it. Both installs appear as **Stageloom** in Preferences > Add-ons.
- **Environment.** Development and testing happen on one Linux machine; the
  build scripts assume `~/.local/share/wine-rhino-12` and a `.wine-rhino9` wine
  prefix, both overridable with the `WINE` and `WINEPREFIX` environment variables.
  Mono's `csc.exe` (ships with wine) builds the C# 5 plugin; a
  `net48`/`net7.0-windows` migration is a recorded no-go through 1.0
  ([ADR 0019](docs/decisions/0019-keep-csharp5-mono.md)), revisited only after
  native Windows/Rhino acceptance.

## Status and roadmap

- **0.9.1 (2026-12-29) is the current release, a correctness patch on the 0.9.0
  release candidate.** The release tree passed `scripts/check-all` **26/26**
  (12/12 steps) in **192.8 s** with the 2026-11-17 baseline enforced (not
  rebuilt); all 26 gated deltas were improvements (smallest -17.01% p50 on
  `roundtrip.full.settle_ms`), with **171 core**, **582 Blender** and **922 C#**
  checks and coverage **91.84%** core / **85.97%** engine/geometry.
  `scripts/scale` passed 38/38 checks in 3.746 s with 516.5 MiB peak RSS and
  `scripts/soak --quick` passed 39 cycles in 20 s on the tree; the full
  one-hour soak evidence remains the 2026-11-19 run. The artifacts are
  `dist/stageloom-0.9.1.zip` (SHA-256 `7deb7299…`) and
  `grasshopper/build/out/Stageloom.gha` (SHA-256 `bc736aae…`); both reproduce
  byte-for-byte, the extension was installed and enabled with its round trip
  passing, and `scripts/check-deployed` reports the deployed plugin current. It
  is published for testing on Windows 11 with Rhino 9 and Blender 5.3. Release:
  [v0.9.1](https://github.com/miscasquel/stageloom/releases/tag/v0.9.1).
- **Next: 0.10.0**, final polish before 1.0: slight branding/theming and
  distribution.
- **Then 1.0.0**, the stability and compatibility release once the supported
  platform matrix passes. The plan, workstreams and acceptance gates are in
  [docs/plan.md](docs/plan.md); no new user-facing feature is planned before
  1.0.

## Support

Issues and support: <https://github.com/miscasquel/stageloom/issues>.

## Layout

```
blender/            Blender add-on (extension support) and its tests
  stageloom/core/    pure Python: codec, hashing, params (no bpy)
  stageloom/blender/ the bpy layer: server, engine, stack, geometry, UI
  stageloom/wheels/  the pinned official websockets wheel (the only source)
  tests/core/       layer A tests
  tests/headless/   layer B tests
grasshopper/        Grasshopper plugin (C#, built with wine csc.exe)
  src/core/         codec, hashing, conversion (RhinoCommon only)
  src/gh/           Stage In, Stage Out, Param components
protocol/fixtures/  golden frames shared by both codecs
tools/fake_gh/      Python stand-in for the GH side, used in Blender tests
benchmarks/         reference performance matrix and recorded baselines
scripts/            test, benchmark and build entry points
docs/
  plan.md           the project plan (authoritative, roadmap)
  protocol.md       protocol v1 specification
  decisions/        decision records
  listing/          icon, screenshots and listing copy for the extension platforms
```

## Credits

Stageloom was inspired by earlier work connecting Grasshopper and Blender:

- **Portal** — Zeke Zhang ([sean1832/Portal](https://github.com/sean1832/Portal),
  Apache-2.0). A live Grasshopper ↔ Blender IPC bridge that showed the workflow
  was practical; its JSON transport was the baseline this project measured its
  binary protocol against.

Portal is a separate project; Stageloom is not affiliated with or endorsed by
it, and none of its code was used for this project.

Stageloom builds on **Blender** and **Geometry Nodes** (Blender Foundation) and
drives **Rhino** and **Grasshopper** (Robert McNeel & Associates). Rhino,
Grasshopper and Blender are trademarks of their respective owners.

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

## Objects, hierarchy and materials

Stageloom carries authored Blender objects, collection DAG hierarchy, material
slots, per-element slot indices and material viewport/PBR records across the
loop under the additive `objects/1` protocol capability. Users work with
native objects on both platforms; there is no separate Stageloom object type.

- **Stage In** emits one native Model Object `Geometry` output of Grasshopper
  `ModelObject`s carrying geometry, names and layers plus namespaced custom
  data (readable `stageloom.*` UserText fields and the lossless
  `stageloom.metadata` payload), including nested collection/block members and
  placements. `Request ID`, `Status` and `Message` stay. The existing
  `Attributes` output is deprecated for the next release and removed in 1.0;
  use `Get Attribute` instead.
- **Stage Out** consumes native model objects/geometry and reads their
  Stageloom metadata to rebuild Blender objects, collections and materials.
  Native Grasshopper components that strip model-object metadata can optionally
  be bracketed by `Get Attribute` / `Store Attribute`: leave `Name` empty (or
  use `stageloom.metadata`) to read the metadata package before the operation
  and rebuild native `ModelObject`s after it. Named geometry attributes use the
  same pair with their normal names.
- **Blender** materializes stage-suffixed prototypes (`<name>-<stage key>`)
  in a stage-owned collection tree, reuses unchanged materials, copies changed
  materials copy-on-write (`<material>-<stage key>`) and applies style-only
  updates without rewriting geometry. Failed applies roll back helpers, names,
  collections and materials.
- **Nested blocks** preserve every member and placement identity, name, layer
  and material metadata. Native layers project each object's primary collection
  path, while readable `stageloom.path` lists every collection path separated
  by `;` (`Root::Child`) so multiple memberships stay inspectable in
  Grasshopper. Material records and slots travel in the attachment for Stage
  Out to restore; material-less objects remain slotless and layer colours never
  become synthetic materials.

There are no mandatory hierarchy/material converter nodes. `Get Attribute`
and `Store Attribute` unify ordinary named geometry attributes with the
metadata transport package on one optional pair. Rhino document interaction
uses native bake/model-object and selection components rather than Stageloom
utility nodes.

First-cut edges: multiple material slots survive in records and custom data,
while Rhino uses the primary native material and warns about extra slots;
image textures are unsupported and warn with fallback colour; shared material
editing is copy-on-write; Rhino material graphs are not transferred beyond the
declared subset.

