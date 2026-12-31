# Stageloom objects, hierarchy and materials plan

**Status:** Design draft, 2026-12-31. Implementation branch:
`feature/object-hierarchy-and-materials`.
**Scope:** Add authored object identity, Blender collection hierarchy, material
slots and material display colour to the Stageloom loop, in both directions.
This supersedes the "Materials, layers, and named object identity from GH" entry
in the "Out of 1.0" list in [`../plan.md`](../plan.md). The release target is
**pre-1.0**: this feature is a 1.0 requirement and 1.0 does not ship without
it. This is an additive protocol capability (`objects/1`) inside protocol v1.

---

## 1. Problem

Stageloom currently carries geometry, named attributes, parameters and block
definitions. It does not carry the authored scene structure around that
geometry:

- Blender collections are not represented except implicitly as nested block
  definitions, and collection members lose their object identity, names,
  materials and display properties.
- On the Rhino side, a block instance lives on one layer while its definition
  members live on others. Reconstructing Blender collection membership from
  Rhino layers therefore produces a "Grasshopper/blocks" layer plus a
  collection-equivalent layer and makes collection-based styling unreliable.
- A Blender object can have several materials, while a normal Rhino object has
  one material. No geometry/material-slot channel exists today.
- GH-returned results are merged into stage-owned helpers, so object boundaries
  and per-object styles are lost.

The feature matters enough to re-open the 1.0 feature set: the maintainer is
the only user and is willing to pursue it.

## 2. Goals and non-goals

**Goals**

- Carry **objects, collection hierarchy, native identity, material slots and
  materials** as first-class data alongside geometry and blocks.
- Treat **layers as a projection of collections**, not as identity. Style lives
  on the object/material, never implicitly on a layer. Rhino projection puts
  each object on its collection layer with explicit material/colour attributes
  when it has a material, and `ByLayer` when it does not.
- Preserve the original object's native identity through stages, including
  stages that carry multiple objects or collection instances.
- Preserve object/collection/material names and hierarchy into and out of
  Blender, with deterministic stage-suffixed names for created datablocks.
- Round-trip multiple material slots fully between Blender and Grasshopper;
  project materials sensibly to Rhino with documented lossy edges.
- Keep legacy frames and definitions byte-for-byte compatible.

**Non-goals**

- No document writes from Stage In/Out themselves. Rhino projection is an
  explicit utility action, like a bake.
- No custom Stageloom GUIDs for objects, collections or materials. Identity is
  the host's native identity.
- No synthetic material for material-less objects. On Rhino they use `ByLayer`;
  a Rhino layer colour is not promoted into a fake Blender material on readback.
- No separate object display-colour channel: display colour comes only from
  material viewport display colours. Material assignment is the style carrier
  at every nesting level.
- No general multi-material projection to Rhino objects in the first cut; the
  data survives, the projection uses the primary slot and warns.
- No image textures. The first cut carries material viewport colour and the
  declared scalar/colour PBR subset only; image nodes are unsupported and warn
  with fallback colour.
- No full Blender node-tree or Rhino material-graph transfer. Only the declared
  common material subset plus preserved passthrough fields.
- No in-place shared material editing: material changes are copy-on-write
  (`<material>-<stage key>`). Editing the shared source material in place is
  not required for now.
- No change to Grasshopper 2, remote connections or the protocol v1 transport.

## 3. Identity model

### 3.1 Native identity, not invented IDs

Every object, collection and material record carries a platform-scoped map of
native identities. A record may have identities on more than one platform after
it crosses hosts.

- **Blender objects/collections/materials:** the persistent native identifier is
  the datablock type plus its unique name (`ID.full_name`, which includes the
  library path for linked datablocks). Blender has no persistent datablock GUID;
  `session_uid` is a session-only live hint (useful to follow a live rename) and
  is never written on the wire as identity. A rename after reopening is a new
  identity under this rule.
- **Rhino objects:** `ObjectAttributes.ObjectId` (GUID). **Rhino layers:**
  `Layer.Id`. **Rhino materials/blocks:** the native material/render-material
  and instance-definition identity Rhino provides.
- **Graph-only Grasshopper geometry:** no Rhino GUID exists until it is added to
  a document/projected. A record simply has no Rhino identity until then.
- Native identity maps are additive: a Blender object baked to Rhino keeps its
  Blender name and gains its Rhino GUID. Either can match on the way back.

Provenance is separate from identity. A stage-created helper records which
original object it derives from without claiming to be that original datablock.

### 3.2 Stages and objects carrying multiple objects

A stage is keyed in the existing way by its stage name (`stage.000`, or the
user-defined name). The object carrying the stage has its own native identity.
A stage result is a separate stage-owned namespace keyed by the **stage key**
plus the originating object's native identity.

**Objects inside a stage keep their own original identity.** This is mandatory
for stages that carry multiple objects or collection instances:

- The object carrying the stage is an object record with its native ID.
- Every object member of a collection instance, every nested member, and every
  object returned through a stage keeps its own original native ID and original
  name — never the carrying stage object's ID.
- A collection instance placement records its own placement object identity
  where one exists (for example the Empty that instances a collection), and its
  children keep their own identities. Shared geometry via a block definition
  does not merge object identity: two placed objects with different IDs remain
  two object records referencing the same geometry definition.
- Stage-carrying objects are not written by their own stage. Stage results are
  materialized as stage-owned helpers/prototypes and instanced back, avoiding a
  dependency loop.

### 3.3 Names of stage-created datablocks

Blender datablock names must stay unique and a stage cannot overwrite the
original object. Every datablock a stage creates is therefore named:

`<original display name>-<stage key>`

Examples:

- `Chair` + stage `stage.000` → `Chair-stage.000`
- `Chair` + stage `stage.001` → `Chair-stage.001`
- collection member `Leg` in a multi-object stage `stage.000` →
  `Leg-stage.000`
- user-defined stage `panels` → `Chair-panels`, `Leg-panels`

Rules:

- The suffix always matches the exact user-defined stage name, including its
  numeric part. Renaming a stage renames its owned datablocks accordingly.
- Collection helpers follow the same rule (`Furniture-stage.000`).
- Display names and hierarchy names remain the originals in records; the
  suffixed name is the actual Blender datablock name (`materialized_as`).
- If a name is already taken, use Blender's normal `.001` collision fallback
  and report it. Stage keys are already globally conflict-checked
  ([ADR 0013](../decisions/0013-stage-key-uniqueness.md)).
- A helper records its `origin` identity. Stage In normalizes an upstream
  helper's origin back to the original authored object, so a chain
  `stage.000 → stage.001` still reports the original ID and creates
  `Chair-stage.001`, never `Chair-stage.000-stage.001`.

### 3.4 Grasshopper-created objects

A GH-created object has no native ID until materialized. It is identified for
reconciliation inside a stage by a **stage-local key** derived from its primary
collection path plus display name, falling back to ordinal for unnamed/duplicate
siblings. This is an internal reconciliation key, not a wire identity. On apply
Blender names the helper `<display name or generated name>-<stage key>`; that
becomes its native Blender identity for later round trips, and Rhino adds a GUID
when projected. Reordering unnamed duplicate siblings is the documented remap
edge.

### 3.5 Collection DAG and primary path

Blender collections form a DAG (multiple parents, objects in multiple
collections). Keep all memberships and order in collection/object records.
Tree-shaped consumers need one path:

- Choose a deterministic **primary collection path** per object: shallowest
  root path, ties broken by collection traversal order and then native ID.
- Grasshopper tree branches and Rhino layers use the primary path.
- Extra memberships stay in the record and are exposed by Object Info; they are
  never silently discarded. Projection to a single Rhino layer uses the primary
  one.

## 4. Data model and wire protocol

### 4.1 Records

Add three header tables behind capability `objects/1`; existing geometry
sections and `definitions` stay the geometry transport.

**Collection record**

- native IDs, display name
- ordered parent IDs, ordered child collection IDs
- ordered member object IDs

**Object record**

- native IDs; optional `origin` provenance reference; display name and
  `materialized_as` (the suffixed Blender datablock name when applicable)
- ordered collection memberships + derived primary path
- kind and geometry reference:
  - `geometry`: base geometry, or `definition + part`
  - `instance`: one instance row (placement) referencing a definition/child
- ordered material slot list: slot index → material ID (by native material ID)

**Material record**

- native IDs and name
- `viewport_color`: raw scene-linear RGBA, from the material's Blender viewport
  display colour (`Material.diffuse_color`), not the Principled base colour
- PBR subset: base colour (linear RGBA), metallic, roughness, alpha, emission
  colour + strength
- namespaced Blender-only passthrough fields (preserved, not interpreted by
  Rhino)

Unknown keys inside records are preserved on round trip. Invalid/missing
records are reported and skipped per record where safe; structural violations
(bad indices/cycles/namespace) are frame errors, matching existing instance
validation style.

### 4.2 Mapping to existing geometry

- Objects reference existing base geometry (`mesh.*`, `crv.*`, `pts.*`) or an
  existing definition and part (`idef.<i>.<p>.*`). Definitions stay pure reusable
  geometry; object identity, names, membership and style live on object records,
  so identical geometry can still be shared by many objects with different
  styles.
- Instance rows gain optional parallel object-index sections:
  `inst.object` (u32, one per row) at frame level and
  `idef.<i>.inst.object` at definition level. They align with `inst.ref_def` /
  `inst.transforms`; absent means legacy rows with no object record. Each
  referenced object record describes the placement or member.
- Collection instance hierarchy is explicit in `collections`; the existing
  nested definitions/rows continue to carry reusable geometry/placement
  matrices. The hierarchy is not inferred from definition names.
- Per-element material assignment is an additive optional section group per
  geometry part (an index into the object's slot list, default slot 0), with
  the same descriptor/domain discipline as attributes (mesh FACE, curve,
  point-cloud as applicable). It participates in validation and yields
  per-element slot indices on GH side.
- Material slots on objects and the `materials` table are separate from
  geometry definitions. Shared materials are referenced by native ID, not
  copied per object.

### 4.3 Capability and compatibility

- Advertise `objects/1` in `hello`/`request`/`welcome` like `blocks/2`.
- A sender only emits object/collection/material tables and the new optional
  sections when the peer supports `objects/1`. Without it, existing behaviour
  (including `blocks/2` split fallback) applies and a visible note explains
  metadata loss. Old peers ignore the new header fields, staying within v1's
  additive rule.
- `definitions` entry shape and all existing sections remain unchanged.
  Absent `objects`/`collections`/`materials` means legacy mode exactly.
- New per-element material sections are validated only when `objects/1` is in
  use; malformed metadata follows the attribute pattern: invalid individual
  descriptors are noted and skipped, structural errors are `bad_frame`.

### 4.4 Hashing and caches

- Definitions' content key remains geometry + nested rows only. Object records
  and materials are separate content, so restyling does not rewrite shared
  definitions.
- Request geometry hash and output hash include the canonical object,
  collection and material tables and placement-object sections. A colour,
  name, membership or hierarchy edit must generate a new frame and reach apply.
- Apply distinguishes geometry/topology change from metadata/style-only change:
  a style/name/membership-only change updates/reconciles records, materials and
  helpers without rewriting unchanged geometry channels. Same-topology repair
  rules still apply.
- Prefix caches, freeze/bake snapshots and rollback include the metadata tables
  and owned helper/material state, so a failed apply restores them exactly.

## 5. Blender extraction (Stage In)

- Emit the carrying object record with its native ID, name, collection
  memberships and material slots.
- Traverse evaluated instances without flattening:
  - object references keep their original native IDs/names/materials and scene
    collection memberships;
  - collection references emit explicit collection records and member object
    records; nested collections keep their hierarchy; every member keeps its
    own object identity and name, not the stage object's;
  - empties instancing collections are placement objects with their own
    identity; their collection's members retain theirs;
  - node-generated GeometrySet instances get object records without native IDs
    and a stage-local key/display name unless a source object identity exists.
- Keep per-object geometry boundaries: one definition part per authored object
  where needed; do not join across object boundaries.
- Read material slots (ordered) and per-element slot indices, material records
  with viewport colour + PBR subset, and collection membership/DAG data.
- Legacy extraction path is untouched when metadata is not emitted (peer lacks
  `objects/1`).

## 6. Blender apply and reconciliation (Stage Out)

### 6.1 Frames with object records

- Materialize one owned helper prototype per object record, grouped in a
  stage-owned collection tree whose names/nesting mirror the collection
  hierarchy; placements become instances through Geometry Nodes as today.
- Names follow §3.3 (`Chair-stage.000`, `Leg-stage.000`, ...). A multi-object
  stage creates each member helper with its own original name + stage suffix.
- A single-object stage's result is `Chair-stage.000`; multiple stages on the
  same object get independent anchors and never mutate each other.
- Assign material slots and per-element material indices to helpers. Resolve
  materials by native Blender material identity:
  - unchanged material reuses the existing material datablock;
  - a material changed in GH is copy-on-write, named `<material>-<stage key>`,
    so one stage never silently restyles another object/source material;
  - no material leaves the object material-less.
- Materials carry style reliably at every nesting level.
- A returned object whose identity is the original source object still becomes
  a helper under the stage anchor (no write into the source object).
- Stage In later normalizes helper provenance to the original identity, while
  retaining the actual helper datablock name and current stage key.

### 6.2 Reconciliation

- The stage anchor is the carrying object + stage key; its owned collection
  tree is reconciled, never blindly replaced:
  1. match records with native IDs by native identity;
  2. match remaining records by stage-local path/name;
  3. create missing helpers/collections, update matched geometry/material
     metadata, remove obsoletes after validation.
- Adding, removing, splitting or merging objects in GH changes the contents
  under the anchor; the anchor and the carrying object's identity do not move.
  Named objects retain their helpers across geometry edits; unnamed ordinal
  objects follow the documented fallback rule.
- Atomic apply uses the existing snapshot/rollback mechanism extended to
  helpers, owned collections, materials and metadata records. Failed apply
  restores everything, including previous names/materials.
- Stage rename renames owned datablocks to the new suffix and updates records;
  stage delete removes only its owned tree/materials; duplicate stage keys keep
  the existing conflict state.

### 6.3 Legacy frames

Frames without object records keep the current merged-helper/base-mesh path,
including existing block definitions, hashes and `.blend` compatibility. The
new path activates only when `objects/1` metadata is present and valid.

## 7. Materials and colour

- Canonical material data lives in the material table; objects embed ordered
  slot references and per-element indices. This satisfies "material embedded on
  the object output" without duplicating full material definitions per object.
- **Display colour is the material's viewport display colour** (`Material.diffuse_color`
  in Blender). Every object colour shown or projected is derived from its
  material; there is no separate object colour field in the model.
- An object without material has no explicit colour; Rhino projection leaves it
  `ByLayer`. Rhino `ByLayer`/`ByObject` is resolved only for inspection or when
  a material exists; it is not converted into a Blender material.
- Wire colour values are raw linear RGBA. Rhino's byte/sRGB colour boundary has
  explicit conversion functions and shared test vectors, following the existing
  attribute colour-space discipline (no implicit curves).
- PBR mapping to Rhino covers the declared subset; unsupported node trees/devices
  warn and fall back to viewport/base colour. Unsupported Blender-only fields
  stay in passthrough.

## 8. Grasshopper surface

### 8.1 Stage In outputs

Keep existing outputs and append (migration-safe):

- **Objects** — a DataTree keyed by primary collection path. Items are a custom
  `StageObject` Goo containing the object record reference, native identity,
  display/materialized name, collection membership and material slot list
  (slot index → material ID), plus geometry/instance payload access.
- **Materials** — a DataTree with the **same branch paths as Objects**, each
  branch holding the full material records used by the objects in that branch,
  tagged with material IDs. Shared material records may repeat across branches;
  Stage Out de-duplicates by material ID. Objects always embed their slot
  references so the two outputs can also be wired independently.

This lets a user inspect style-tree branches by collection, wire materials
alongside objects, edit one material once, and recombine without reconstructing
names or hierarchy.

### 8.2 Core components and clusters

First-class components (with Migration support per ADR 0030), like Attribute
Get/Set:

- unpack/assemble object records ↔ native geometry/instances + records
- get/set object style: material slots, per-element slot indices, membership
- get/set material fields (viewport colour, PBR subset)
- object info: native IDs, names, origin, primary/full collection paths, slots

Thin shipped clusters for higher-level workflows:

- split/filter/re-group geometry by collection path
- preserve/reattach metadata around native GH operations with explicit
  item/list/tree matching policy
- remap material trees / copy style between objects
- build collection trees / assemble objects from geometry + metadata
- explicit Rhino projection/readback helpers (§9)

Geometry operations remain native Grasshopper geometry; records are not hidden
inside geometry so native components keep working. If operations change item
counts without reassembly, Stage Out warns and uses plain-geometry fallback for
unmatched items.

### 8.3 Stage Out inputs

Append optional `Objects` and `Materials` inputs alongside existing `Geometry`
(legacy path). Precedence:

- plain geometry only → current legacy Stage Out path, targeting the carrying
  object as today;
- Objects (+ optional Materials tree) → object hierarchy path described in §6;
- both → objects supply metadata/geometry; any extra plain geometry inherits
  the stage object's default record and warns if ambiguous.

Old documents gain the new parameters/outputs through the existing `Read()`
migration mechanism; saved wires, IDs and persistent data are preserved.

## 9. Rhino projection and readback

Projection is an explicit utility component/cluster action; Stage In/Out do not
write the Rhino document. Its rule is: **layer = collection hierarchy;
attribute = object/material style**.

### 9.1 Blender/GH → Rhino

- Create/update definition layers from collection primary paths; use layer IDs
  for matching on later projections. Store source native references in
  object/layer user text for cross-host matching (these are references, not
  invented identities).
- Rhino gives every object exactly one layer (`ObjectAttributes.LayerIndex`);
  block instances are not a membership mechanism for definition members.
  Therefore collection membership with several parents cannot be represented
  natively on one Rhino object: projection uses the primary collection path and
  preserves extra memberships as data. Duplicating an object/instance per
  collection layer is not part of the first cut and would be a separate
  utility if ever needed.
- Place each object/definition member on its own collection layer. Block
  instances are placements on their own collection layer; definition members
  stay on theirs with their own attributes — no catch-all "blocks" layer.
- Object with a material: explicit object colour from primary material's
  viewport display colour and a native Rhino material from the PBR subset;
  explicit object attributes, not ByLayer style inheritance.
- Object without material: `ColorSource = ByLayer` (and material by layer/none);
  layer colour controls appearance.
- Extra material slots are preserved in records and warned about; first-cut
  projection uses primary slot only. A future optional utility can split by
  material without changing the protocol.
- Rhino-created/GH-baked objects receive native Rhino GUIDs; those identities
  are added to records for the return trip.

### 9.2 Rhino → Blender/GH

Two entry points are supported:

- **Explicit inputs**: objects passed as Grasshopper/Rhino `ModelObject`
  wrappers (for example from a bake, selection or model-object component);
- **Document query component**: a Stageloom readback component that gathers
  document objects by layer, selection, group or filter.

Both produce the same object records; neither invents identities.

- Read native object GUID, layer GUIDs/path, names, explicit colours and native
  material references.
- Map layer hierarchy back to collection records (by GUID, then name fallback),
  objects to object records preserving GUIDs, native materials to material
  records preserving native IDs/names and deriving viewport colour from the
  Rhino material's diffuse display colour.
- Resolve ByLayer/ByObject inheritance when a material exists; material-less
  objects stay material-less. Never synthesize a Blender material from a layer
  colour.
- Missing/ambiguous names or unsupported material graphs warn; geometry still
  travels by the normal conversion path.

## 10. Compatibility and documentation

- New ADR (next free number, expected ADR 0031) records identity, stage naming,
  collection DAG projection, material subset and protocol capability.
- Update `docs/protocol.md`: `objects/1` tables, row-object sections,
  material-slot channel, validation rules, hash rules, capability negotiation.
- Update `docs/plan.md` §4 scope exclusion and link this plan as a pre-1.0
  requirement.
- Update `README.md`, `CHANGELOG.md`, `KNOWN_ISSUES.md` when implementation
  lands. Existing protocol fixtures stay unchanged; add new golden fixtures and
  validation vectors for metadata tables, row mappings, material slots/colours
  and malformed inputs.
- Preserve protocol v1, existing `blocks/2` behaviour and `.blend`/`.gha`
  compatibility; old peers fall back with notes as specified.

## 11. Delivery phases

1. **ADR + schema/fixtures**
   - Lock wire tables, native ID shapes, primary path rule, stage naming rule,
     material colour conversions, validation and hash rules.
   - Add golden fixtures and shared validation cases.
2. **Both codecs**
   - Python core and C# core: encode/decode/validate object, collection,
     material tables and optional sections; canonical ordering; capability
     negotiation; drift checks and fuzz updates.
3. **Blender extraction**
   - Collection instance traversal preserving original object IDs/names/
     hierarchy for multi-object stages; material slots/colours; keep legacy path.
   - Headless tests for nested collections, shared definitions with distinct
     object IDs, multi-stage provenance and multi-material meshes.
4. **Blender apply/reconcile**
   - Stage-anchored helpers, names `<name>-<stage key>`, material copy-on-write,
     helper create/update/remove reconciliation, style-only fast path, extended
     rollback snapshots, stage rename/delete cleanup.
   - Headless tests for multiple stages, changing GH object sets, failed apply
     rollback, legacy frames and nested material display.
5. **Grasshopper**
   - Stage In Objects/Materials trees; Stage Out optional inputs; core
     components; thin clusters; migration tests for old component archives.
6. **Rhino projection/readback**
   - Explicit utility component; native GUID/layer/material mapping, ByLayer
     rule, block placement/member layers, user-text references; live Windows
     acceptance checks.
7. **Docs and gates**
   - ADR, protocol/plan/README/CHANGELOG/KNOWN_ISSUES updates; run focused
     tests, quick gate, then full gate/scale/soak as appropriate.

## 12. Acceptance matrix

- **Multi-object stage**: collection instance with nested collections and
  multiple objects arrives with original object IDs, original names and exact
  hierarchy. Returning to Blender creates helpers named
  `<original name>-<stage key>` for every member, never merging members into
  the carrying object's ID; two objects sharing a definition stay distinct.
- **Stage identity/multiple stages**: `Chair` with `stage.000` and `stage.001`
  produces independent trees; editing/removing one stage never mutates the
  other; renaming a stage renames its owned datablocks exactly to the new stage
  name; upstream provenance normalizes to the original ID.
- **Changing GH definition**: add/remove/replace objects reconciles under the
  fixed stage anchor; retained native IDs keep their helpers; obsolete helpers
  removed only after validation; failure rollback restores names/materials.
- **Materials**: multiple slots and per-element indices round-trip Blender ↔ GH;
  unchanged materials reuse existing Blender datablocks; changed materials are
  stage-suffixed copies; colour comes from material viewport display colour;
  material-less objects project ByLayer and do not gain synthetic materials on
  readback.
- **Rhino projection**: no dual "blocks/collection" layer; each object/block
  member sits on its collection layer; explicit material/colour only when a
  material exists; native Rhino GUIDs and layer IDs match round trips; extra
  slots warn and survive in records.
- **Compatibility**: legacy frames, old `.blend` stages, old GH component
  archives and `blocks/2` fallback still work unchanged; capability mismatch
  notes metadata fallback.
- **Performance**: large collection instances/many objects stay within existing
  budgets; style-only updates avoid geometry rewrites; scale/soak checks cover
  metadata snapshots.

## 13. Risks and open checks

- Blender native names are the persisted identity; cross-session renames look
  like new objects (live session follows via `session_uid` only). Accepted
  trade-off for using native IDs.
- Verify exact Rhino material/render-material identity available in Rhino 9 and
  its viewport/diffuse colour mapping under wine; document fallbacks.
- Verify the two Rhino readback entry points (explicit ModelObject inputs and
  document query component) produce identical records and colour inheritance.
- Unnamed GH-created duplicate objects reconcile by ordinal; reordering can
  remap them. Named/path-keyed objects do not.
- Verify material assignment and material viewport display colour per
  prototype and nested instance during the apply spike.
- Multi-material Rhino projection is primary-slot-only in the first cut; warn
  visibly and retain all slots in records.
- Stage helper/meta rollback and provenance normalization across multiple
  stages are the highest-complexity areas; test them before UI polish.
