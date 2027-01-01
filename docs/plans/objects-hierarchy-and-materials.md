# Revised plan: native objects, hierarchy and materials (`objects/1`)

**Date:** 2027-01-01
**Status:** Approved for implementation, 2027-01-01.
**Branch:** `feature/object-hierarchy-and-materials`
**Supersedes:** the record/StageObject workflow in the first objects/1
implementation on this branch. Before merge, `objects/1` is revised in place
because it has not shipped.

---

## 1. Decisions locked by this revision

1. Stage In emits native Grasshopper `ModelObject` items carrying geometry,
   native attributes and Stageloom custom data.
2. Stage In keeps `Request ID`, `Status`, `Message` and one geometry output.
   Its existing `Attributes` output remains for the next release, is marked
   deprecated, and is removed in 1.0. Use `Get Attribute` instead.
3. Grasshopper migration covers only released 0.9.1 component archives.
   Interim branch-only archives are not a compatibility target.
4. Native Grasshopper operations strip object metadata. Optional external
   the unified `Get Attribute` / `Store Attribute` nodes carry metadata across
   those operations and rebuild native `ModelObject`s with the metadata
   reattached.
5. Stageloom metadata lives in native Rhino UserData/UserText (namespaced,
   versioned payload) on objects, block definition members, placements,
   layers and materials.
6. Rhino uses the primary native material for an object; extra material slots
   and per-element slot indices survive in custom data with visible warnings.
7. Remove `Project to Rhino`, `Rhino Readback`, and `Rhino Document Query`.
   Stage In/Out expose native objects; native Rhino bake/model-object/selection
   components handle document interaction.

---

## 2. Goals and non-goals

### Goals

- Users work with **native Blender objects/collections/materials** and
  **native Rhino/Grasshopper ModelObjects**, never a parallel Stageloom object
  type.
- Preserve authored object identity, collection hierarchy, names, material
  slots, materials and display colour through Stage In, Grasshopper and
  Stage Out.
- Preserve objects nested inside collection instances and block definitions:
  members keep their own identities, layers, materials and metadata;
  placements keep their own identities.
- One default Grasshopper workflow: native objects wire in from Stage In,
  through ordinary Grasshopper/Rhino components, and back to Stage Out. Extra
  wiring is optional and limited to carrying metadata through components that
  strip it or writing/reading object data.
- Keep legacy frames and the legacy geometry-only path byte-for-byte
  compatible.
- No performance regression. Metadata attachment must happen during the
  normal geometry conversion pass.

### Non-goals

- No custom Stageloom GUIDs; identity is the native host identity.
- No synthetic material for material-less objects; Rhino uses `ByLayer` and
  readback does not promote layer colour into a material.
- No separate object display-colour channel; colour derives from material
  viewport colour.
- No mandatory hierarchy↔layer or material converter nodes. Those are plan B
  and require explicit approval only if benchmarks prove a material regression
  in native conversion.
- No image textures or general node-graph transfer; only the declared PBR
  subset plus preserved passthrough fields.
- No in-place shared-material editing; Blender applies copy-on-write
  `<material>-<stage key>`.
- No change to Grasshopper 2, remote connections, or protocol v1 transport.

---

## 3. Native carrier architecture

### 3.1 Rhino / Grasshopper objects

Stage In produces Grasshopper `ModelObject` goos. Each carries:

- the actual Rhino geometry (`Mesh`, `SubD`, `Curve`, `Brep`, `PointCloud`,
  `Point`, or block instance representation);
- native Rhino object attributes: name, layer index, colour source,
  material source/index, user data/text;
- native Rhino material for the primary slot when one exists;
- a namespaced, versioned Stageloom attachment payload in UserData/UserText.

The attachment payload holds only what native Rhino types cannot represent or
what must round-trip to Blender:

- native Blender and Rhino identity maps (`platform -> id`);
- helper provenance/origin and `materialized_as`;
- all collection memberships and the derived primary collection path;
- ordered material slot references and per-element slot indices;
- Blender-only material passthrough and unknown preserved record keys;
- explicit source references for cross-host matching.

Native layers, names, materials, viewport colours and PBR fields use native
Rhino values. Metadata keys are namespaced (`stageloom.<version>...`) and
unknown keys are preserved on round trip.

### 3.2 Nested blocks and collection instances

- A Rhino `InstanceDefinition` represents a collection/block definition.
  Every member object inside it is a native model object with its own
  attributes: name, layer, material, identity, custom data.
- A block placement carries its own native attributes and placement identity
  on its own collection layer.
- Nested definitions recurse without flattening. Shared definitions remain
  shared; distinct placements remain distinct objects.
- No catch-all “blocks” layer. Each member and placement uses its collection
  path layer.
- Stage Out reads the native definition graph recursively and rebuilds the
  Blender collection tree, helper prototypes, instance rows and materials.

### 3.3 Blender objects

- Source of truth is Blender's native `Object`, `Collection` and `Material`
  data plus native custom properties only for internal provenance on hidden
  stage helpers.
- Stage In traverses the evaluated geometry and native collection/material
  graph once.
- Stage Out rebuilds native stage-owned helpers/collections/materials with
  `<display name>-<stage key>` naming, copy-on-write materials, style-only
  updates, atomic rollback, and stage rename/delete cleanup.
- Users do not manage Stageloom record objects or record trees.

---

## 4. Wire protocol (`objects/1`, revised before release)

Keep protocol v1 framing; revise the unmerged `objects/1` metadata shape so
attachments correspond to native object scopes:

- **Base object attachment**: base geometry scope.
- **Definition member attachment**: definition index + part, including nested
  collection/block definitions.
- **Placement attachment**: top-level and nested instance rows via
  `inst.object` / `idef.<i>.inst.object`, with placement identity, layer path,
  material slot references and custom data.
- **Collection/layer records**: DAG hierarchy, names and native identities;
  primary path is deterministic, extra memberships stay attached to objects.
- **Material records**: shared table referenced by native material ID; primary
  slot maps to native Rhino material, extra slots and per-element indices are
  preserved in attachments.
- **Per-element material sections**: optional `mat.*` descriptor group with
  face/curve/point domains, validated only when `objects/1` is used.
- Unknown keys inside records are preserved.
- Structural violations (bad indices, cycles, namespace mismatch) are
  `bad_frame`; malformed individual descriptors are noted and skipped.
- Hashes fold canonical attachment tables and material descriptors into
  geometry hash and output hash. Definition content keys remain geometry +
  nested rows only.
- Absent `objects/1` metadata means legacy mode exactly.

Exact header field names, attachment record shape, hashing order and fixtures
are fixed in ADR 0031 (revised) and `protocol/sections.json` during phase 1.

---

## 5. Grasshopper surface

### 5.1 Stage In

Outputs:

- `Geometry` — single native object output: `ModelObject` items, including
  nested block references/definitions where required by Rhino's model object
  representation.
- `Request ID`
- `Status`
- `Message`
- `Attributes` — **deprecated**, retained for the next release only; documented
  as removed in 1.0. Use `Get Attribute` instead.

Removed from the branch implementation:

- `Objects` and `Materials` tree outputs;
- `StageObject` and `StageMaterial` goos;
- duplicate geometry-conversion pass for payload trees.

Stage In attaches metadata during its one normal conversion pass. Native
Grasshopper/Rhino model-object, layer, material, user-text and PBR components
can inspect and edit the native object data directly.

### 5.2 Stage Out

Inputs remain the native shape:

- `Key`
- `Geometry` — native `ModelObject`, block instance/reference, or plain
  geometry goos.
- `Enabled`

No `Objects`/`Materials` inputs. Stage Out reads metadata from native
attributes/UserData/UserText and native materials. If geometry arrived through
a native operation that stripped metadata, plain geometry follows the
documented fallback rule: inherit the stage/default object record where
unambiguous, warn where ambiguous, and never invent native identity.

### 5.3 Optional data nodes

The existing generic attribute components are unified with metadata transport
and named like Blender's attribute nodes. Only one pair is provided:

- **Get Attribute**
  - Input: native `ModelObject`/geometry (including block definition members
    where exposed) and an attribute name.
  - With a geometry attribute name, output the values on the existing Blender
    type/domain channels.
  - With an empty name or the reserved `stageloom.metadata` key, output the
    canonical Stageloom attachment package for the object (identity, origin,
    collections, material slots/indices, unknown fields) as a string value.

- **Store Attribute**
  - Inputs: geometry/model object, name, values and optional domain.
  - With a geometry attribute name, store the named attribute on the geometry
    as before.
  - With an empty name or the reserved `stageloom.metadata` key, rebuild/wrap a
    native `ModelObject` with the metadata reattached, including native
    layers/names and nested block references where supported.
  - Mismatches and invalid packages warn and fall back safely rather than
    attaching metadata to the wrong object.

These nodes are optional; direct Stage In → native nodes → Stage Out works
when native components preserve model objects.

Removed from the branch:

- `Object Info`, `Object Style`, `Material Get`, `Material Set`,
  `Object Unpack`, `Object Assemble`;
- `Project to Rhino`, `Rhino Readback`, `Rhino Document Query`;
- any mandatory Stageloom object/material tree wiring.

### 5.4 Migration

- Migrate released 0.9.1 archives with existing `Read()` mechanism.
- Keep Stage In geometry/Request ID/Status/Message/Attributes declarations
  compatible for the next release.
- Remove branch-only Objects/Materials inputs/outputs and custom goo types
  without migration obligations.
- `Attributes` output deprecated in docs/UI and removed in 1.0.

---

## 6. Conversion rules

### 6.1 Stage In (Blender → native Rhino objects)

1. Traverse evaluated `GeometrySet`, Blender objects, collection DAG and
   materials in one conversion pass.
2. Emit native Rhino geometry and nested `ModelInstanceDefinition`/block
   structures.
3. Attach native layer hierarchy from primary collection paths.
4. Attach native Rhino materials for primary slots; map viewport colour and
   PBR subset; keep passthrough/unknown data in material UserData/UserText.
5. Attach object metadata UserData/UserText to every top-level object,
   definition member and placement.
6. Material-less objects remain material-less/native `ByLayer`.
7. Preserve original identities and names through nested blocks; normalize
   upstream helper provenance to original authored object identity and retain
   `materialized_as`.

### 6.2 Stage Out (native objects → Blender)

1. Extract metadata from ModelObject attributes/UserData/UserText, nested
   definitions and placements; validate all records before mutation.
2. Match existing stage helpers by native identity, then stage-local
   path/name/ordinal fallback.
3. Create/update/remove stage-owned helpers, collection trees, materials,
   slots and nested instances atomically.
4. Style/name/membership-only changes update metadata/materials without
   rewriting geometry channels.
5. Changed/new materials are copy-on-write `<material>-<stage key>`; unchanged
   materials reuse native datablocks; material-less stays slotless.
6. Primary native material edits update slot 0; extra slots/per-element
   indices remain preserved from metadata with warnings when Rhino projection
   lost them.
7. Rollback restores names, helpers, collections, materials, slots and records.
8. Stage rename renames owned datablocks/prototypes/collections/materials to
   the new suffix; stage delete removes only its owned tree/materials.

### 6.3 Native document interaction

- Stage In/Out never write the Rhino document themselves.
- Projection/readback use native Rhino/Grasshopper bake, model-object,
  selection and document-query components.
- Stage Out accepts ModelObjects produced by native document/selection
  components; no Stageloom Rhino utility nodes.

---

## 7. Materials and colour

- Material data has one canonical record; objects reference slots.
- Viewport display colour is always material viewport colour
  (`Material.diffuse_color` in Blender); no object display colour field.
- Rhino native material receives primary viewport colour and PBR subset; any
  remaining declaration stays in namespaced custom data.
- Wire values are raw linear RGBA; explicit linear↔sRGB conversion helpers and
  shared `protocol/color-vectors.json` remain the boundary contract.
- Unsupported Rhino/Blender material graphs warn and use fallback
  viewport/base colour; passthrough fields survive only where both sides
  preserve them.
- Multiple slots and per-element indices round-trip on the metadata wire;
  native Rhino projection uses primary slot and warns visibly.

---

## 8. Performance and plan B gate

- Keep the recorded performance baseline; metadata-active paths must also be
  benchmarked.
- Add gated metadata-active scenarios:
  - multi-material mesh;
  - multiple authored objects;
  - nested collection/block instances;
  - style-only updates and repeated apply.
- Stage In/Out single-pass conversion; no duplicate geometry payload tree, no
  extra mesh copies, no per-object conversion nodes.
- Gate remains +5% max; any regression needs quantified offsetting gain.
- **Plan B converter nodes** (hierarchy↔layer, BlenderMaterial↔RhinoMaterial)
  are not implemented unless native conversion benchmarks show a material
  regression. They require explicit user approval with the measured data.

---

## 9. Implementation phases and commit sequence

1. **Spike and decisions**
   - Verify Rhino 9 `ModelObject` construction with geometry, attributes,
     layers, materials and UserData/UserText without requiring a document.
   - Verify nested block/instance representation through `ModelObject` and
     Grasshopper native model-object components.
   - Verify metadata behavior through representative native GH operations.
   - Lock payload namespace/version; adjust plan if spike reveals constraints.

2. **Protocol, codecs and fixtures**
   - Revise `objects/1` attachments/placement/member/material records.
   - Update Python and C# validators/hashers, ADR 0031, `docs/protocol.md`.
   - Add golden fixtures and validation vectors for nested members/placements,
     primary/extra slots, colours, malformed inputs.
   - Update both codec test suites and fuzz cases.

3. **Grasshopper native carrier**
   - Replace Stage In outputs with `ModelObject` carrier; attach metadata during
     single pass; keep deprecated `Attributes` output.
   - Rework Stage Out to consume native objects/definitions/placements.
   - Remove StageObject/StageMaterial goos, Objects/Materials trees and branch
     utility components.
   - Unify the existing generic attribute pair with metadata transport as
     `Get Attribute` and `Store Attribute`.
   - Migration tests from 0.9.1 archives.

4. **Blender reconciliation**
   - Adapt extraction/apply to revised attachments and nested blocks.
   - Preserve naming, material copy-on-write, style-only path, rollback and
     stage cleanup.
   - Headless tests: nested collections/blocks, distinct member/placement IDs,
     multi-material/per-element indices, stage rename/delete, failed rollback,
     legacy frames.

5. **Rhino/native conversion hardening**
   - Native material/layer/UserData serialization on Stage In/Out.
   - Multi-slot warning path and primary-slot update semantics.
   - Remove all Rhino utility components and their tests.

6. **Performance**
   - Add metadata-active benchmark scenarios and tests.
   - Run `scripts/bench-baseline` on quiet machine; prove no regression.
   - Decide whether plan B is needed; do not implement without approval.

7. **Docs and gates**
   - Update plan docs, README, CHANGELOG, KNOWN_ISSUES, fixtures README,
     performance ledger.
   - Run focused tests, quick gate, full gate, scale/soak, install/verify.

---

## 10. Acceptance matrix

- **Native workflow:** Stage In emits one geometry output of native
  `ModelObject`s; wiring directly to native model-object/layer/material/
  user-text nodes and back to Stage Out works without mandatory Stageloom
  nodes.
- **Get/Store Attribute:** after a native GH operation strips metadata,
  `Get Attribute` → operation → `Store Attribute` restores native objects with
  identities, layers, materials and custom data; mismatches warn.
- **Nested blocks:** collection instances and nested blocks preserve every
  member and placement identity/name/layer/material; shared definitions stay
  shared, placements distinct; no catch-all layer.
- **Stage identity/lifecycle:** multiple stages on one object produce
  independent stage-suffixed helpers/trees; edit/remove/rename one never
  mutates another; upstream provenance normalizes to original identity.
- **Materials:** primary native Rhino material edits round-trip; extra slots
  and per-element indices preserve with warnings; unchanged materials reuse,
  changed materials copy-on-write; material-less stays `ByLayer`/slotless;
  layer colour never becomes a synthetic material.
- **Rollback/reconcile:** helper addition/removal/replacement reconciles under
  fixed anchor; failed apply restores names/materials/collections exactly;
  style-only updates skip geometry writes.
- **Compatibility:** legacy frames, 0.9.1 `.gh` archives and legacy `.blend`
  files work; deprecated `Attributes` output remains until 1.0; removed branch
  components are gone; capability mismatch warns visibly.
- **Performance:** metadata-active and legacy benchmarks stay within the +5%
  gate with no extra conversion pass; plan B only with measured regression and
  explicit approval.

---

## 11. Implementation checks (not user decisions)

- Exact `ModelObject` API support for creating in-memory objects with
  attributes/layers/materials and whether nested block references are passed
  as `ModelObject`s inside one generic output.
- Exact UserData vs UserText choice per field so Rhino displays useful data
  while preserving opaque/unknown fields.
- Exact canonical attachment JSON layout and whether any existing branch wire
  names remain useful.
- Native GH node behavior for metadata preservation across common transforms;
  name/metadata handling in `Store Attribute`.
