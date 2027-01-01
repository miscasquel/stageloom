# ADR 0031: Objects, collections and materials protocol (`objects/1`)

**Status:** Accepted, 2026-12-31.
**Context:** The object hierarchy and materials plan
([`../plans/objects-hierarchy-and-materials.md`](../plans/objects-hierarchy-and-materials.md))
adds authored object identity, Blender collection DAGs, material slots and
materials to protocol v1. The additions must stay additive for old peers and
preserve legacy frames byte for byte.

## Decision

### Capability and tables

The capability string is `objects/1`, advertised by Grasshopper in `hello` and
by Blender in `request` alongside `blocks/2`. A sender only emits the tables
below when its peer advertised `objects/1`; without it the legacy path runs and
the stage reports a metadata-loss note. `objects/1` is negotiation only and is
never hashed.

Three optional header tables are added:

- `collections`: array of collection records.
  `ids` (platform → native ID map), `name`, ordered `parents`, `children`
  (collection-table indices) and `objects` (object-table indices).
- `objects`: array of object records.
  `ids` (platform → native ID map; may be empty for GH-created objects),
  optional `origin` (same map shape: provenance), `name`, optional
  `materialized_as`, ordered `collections` (collection-table indices),
  `primary_path` (ordered collection display names, derived), `kind`
  (`geometry` or `instance`), `geometry` (`"base"` or
  `{"definition": i, "part": p}`), `instance` (`{"definition": i}`) and
  ordered `slots` (material-table indices or `null` for an empty slot).
  An optional `transform` (16 finite numbers, `inst.transforms` layout) on a
  base geometry record carries the stack object's world transform in metres;
  request sections stay stack-local, Stage In places native objects at the
  document transform, and Stage Out maps top-level geometry and rows back to
  stack-local without double-transforming definitions. Unknown keys are
  preserved.
- `materials`: array of material records.
  `ids`, `name`, `viewport_color` (raw scene-linear RGBA), PBR subset
  `base_color`, `metallic`, `roughness`, `alpha`, `emission_color`,
  `emission_strength`, and an open `passthrough` object (namespaced
  Blender-only fields preserved verbatim). Unknown keys are preserved.

Native identities use a platform map. Blender values are
`OBJECT:<full_name>`, `COLLECTION:<full_name>`, `MATERIAL:<full_name>` (the
datablock type plus `ID.full_name`, which includes a library path); Rhino uses
the native GUID strings. Blender `session_uid` is a live-session hint only and
is never written on the wire.

### Optional sections

- `inst.object` (u32, one per row) and `idef.<i>.inst.object` (u32) are
  optional parallel sections for the existing instance rows. They index the
  `objects` table (`0xFFFFFFFF` means no object record, e.g. a bare collection
  placement) and are all-or-nothing with their row pair. Absent means legacy
  rows with no object record.
- Per-element material assignment uses `mat.<j>.indices` (or the scoped
  `idef.<i>.<p>.mat.<j>.indices` / `idef.<i>.mat.<j>.indices`) u32 sections
  and an optional `material_indices` header list of descriptors:
  `{"group":"mesh"|"subd"|"crv"|"pts", "domain":"FACE"|"CURVE"|"POINT",
  "count": N, "section": "...", "definition": i?, "part": p?}`. An absent
  entry defaults to slot 0. The descriptor namespace and definition/part
  targeting follow the attribute rules; malformed individual descriptors are
  noted and skipped, structural namespace/index/cycle errors are `bad_frame`.
  Mesh/SubD use `FACE`, curves `CURVE`, point clouds `POINT`.

### Primary path and hashing

Primary collection path is derived deterministically: the shallowest root path
from a collection with no parents, ties broken by collection-table order and
then native Blender ID; a cycle or out-of-range reference is `bad_frame`.

Geometry hash folds the canonical `objects`, `collections`, `materials` tables
and `material_indices` descriptors in as synthetic entries named `objects`,
`collections`, `materials` and `mat.descriptors` (after the existing
`attr.descriptors`/`definitions` entries; canonical JSON), so any colour, name,
membership or hierarchy edit moves the request ID. Output hash folds them the
same way after `attr.descriptors` and `definitions`, in the order `objects`,
`collections`, `materials`, `mat.descriptors`. Definition content keys remain
geometry plus nested rows only.

### Blender and Rhino projection

Colour conversion between raw linear wire values and Rhino's byte/sRGB
boundary is explicit (`core/colors.py`, `core/ColorSpace.cs`) and pinned by
`protocol/color-vectors.json`.

Blender stage-created datablocks are named `<display name>-<stage key>` with
Blender's normal `.001` collision fallback. Upstream helpers normalize their
provenance to the original authored identity on Stage In. Rhino projection
uses layers for the primary collection path; material records and slots travel
in the object attachment and readable UserText for Stage Out to restore.
Native Rhino render-material assignment and reading native Rhino material
edits back remain a first-cut edge (see `KNOWN_ISSUES.md`), while material-less
objects never gain synthetic materials on readback.

## Consequences

Old peers ignore the new fields and stay byte-compatible; new peers negotiate
`objects/1` explicitly. Protocol v1 framing is unchanged. Both codecs share
golden fixtures, validation vectors and the canonical hash rules above.

### Grasshopper native carrier (revised 2027-01-01)

Stage In exposes one geometry output of native Grasshopper `ModelObject`s.
Stageloom metadata travels as a namespaced `stageloom.metadata` UserText
attachment on each native object; native layers, names and geometry stay native
Rhino values, while material records and slot references travel in that
attachment and readable UserText. Nested block definitions keep member
`ModelObject`s with their own metadata and placements keep their own identity.
Stage Out consumes native `ModelObject`s/geometry and reconstructs the wire
tables from their attachments. There is no custom `StageObject` or
`StageMaterial` goo and no Objects/Materials tree wiring.

The existing generic attribute pair is unified with metadata transport as
`Get Attribute` and `Store Attribute`: named attributes keep their Blender
type/domain channels, while an empty name or the reserved
`stageloom.metadata` key reads a canonical attachment package or rebuilds a
native `ModelObject` with metadata reattached. These optional data nodes carry
attachments across native Grasshopper operations that strip model-object
attributes. Base-object transforms travel as native geometry placement and
`stageloom.transform` custom data; Stage Out uses the request's field to
restore stack-local response coordinates. Readable `stageloom.path` joins all
of an object's collection paths with `;` (path segments `::`), while its native
layer remains the deterministic primary path; Stage Out still restores every
membership from the wire tables. The
Stage In `Attributes` output is deprecated for one release and removed in 1.0;
Rhino projection/readback/query utility nodes are removed because native
Rhino/Grasshopper model-object, bake and selection components cover document
interaction. The wire tables and protocol remain unchanged behind this
carrier.
