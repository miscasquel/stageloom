# Stageloom protocol v1

Stageloom is the new name for GH Stack. The wire protocol is unchanged (v1).

**Status:** protocol v1, frozen for 1.0. The pre-launch draft was renumbered
from v2 to v1 on 2026-12-19, before any public contract shipped; the wire
layout is otherwise unchanged. Additive changes stay within v1 and are recorded
in the changelog (§11); a breaking change needs a version bump.
**Scope:** the messages between the Blender add-on (`stageloom`, WebSocket server) and the Grasshopper plugin (`Stageloom.gha`, WebSocket client).

---

## 1. Overview

- Blender listens on `127.0.0.1:59130` (configurable). GH connects.
- Each message is one binary WebSocket message: a small JSON header describing the message, followed by raw binary sections for geometry.
- Blender owns identity and caching. It computes geometry hashes and request IDs. GH echoes them back and never computes them.
- Parameters travel as JSON values in the header. Geometry travels as binary sections.
- Nothing is polled. Both sides push.

## 2. Transport

- Library on the Blender side: `websockets` 17.2 (pure Python). The server runs on a background thread. Blender's main thread reads a queue.
- Library on the GH side: the plugin's hand-rolled `MiniWsClient` over a
  `TcpClient`, on a background thread.
- Loopback only. No authentication in v1. Connections from non-loopback addresses are refused.
- Maximum message size: 512 MiB. The Blender server enforces it at the
  WebSocket layer (`websockets` `max_size`) before the payload is buffered; an
  incoming message over it is closed with WebSocket code 1009 (no application
  error can be sent once the transport is closing). Maximum header size: 1 MiB,
  enforced by the codec; a frame with an over-cap header inside the message cap
  is answered with `error` code `too_large` when a message can still be sent,
  and dropped.
- Transport buffers are bounded. Blender admits decoded frames into its
  incoming queue up to 32 items and 64 MiB; an empty queue also admits one
  frame up to the 512 MiB protocol cap. A connection that exceeds either budget
  is answered with `error` code `too_large` when still writable and closed
  without disturbing other sessions. Blender's outgoing send queue uses the
  same 32-item / 64 MiB budget, with the same single-frame allowance when
  empty; a full queue makes `send()` refuse the frame (`False`) so the stage
  retries rather than buffering. Python decodes section
  payloads into compact stdlib `array.array` buffers; the wire format is
  unchanged.
- Keepalive: the WebSocket layer's own ping - every 5 s from Blender, a peer
  that does not pong within 20 s is dropped. There is no application-level
  `ping`/`pong` in v1 (the message types are reserved, §4.5). A dropped socket
  shows as `disconnected`; the stage keeps its last good output until the client
  reconnects with `hello` (protocol §8.8).
- A socket write failure is terminal for that connection, not a dropped frame:
  both sides close the failed socket, let the blocked reader exit, and run
  normal session teardown. GH then retries with backoff (§7).

## 3. Frame

```mermaid
flowchart LR
    L["u32 little-endian<br/>header length in bytes (4 bytes)"] --> H["header: UTF-8 JSON<br/>canonical, no BOM"] --> S["sections: raw bytes<br/>in header order"]
```

- All numbers in binary sections are little-endian. Floats are IEEE 754 single precision (`f32`) unless stated.
- The header is a JSON object with at least `type` and `v`. A `sections` array may be present (see §5). Each entry gives `name`, `dtype`, `shape`, and `bytes`.
- The sum of `bytes` over all sections must equal the length of the payload after the header. Anything else is a `bad_frame` error.
- Canonical header encoding: UTF-8, keys sorted, no insignificant whitespace (`separators=(",", ":")` in Python; the equivalent in C#). Fixtures depend on this.
- Header numbers are JSON integers or IEEE 754 doubles. Integers are signed 64-bit; a token outside `-2^63..2^63-1` is a `bad_frame`, never a rounded double. Float text is Python's `repr` for every finite double: shortest round-trip digits, fixed notation for decimal exponents `-4..15`, scientific outside, lowercase `e` with at least two exponent digits, and `.0` on integral fixed values (`1e15` is `1000000000000000.0`, `1e16` is `1e+16`, negative zero is `-0.0`). Non-finite values are not valid in a header.
- `protocol/number-corpus.json` is the cross-language vector for that float text. Both the Python core test and the C# console test check every entry.
- The header may also carry two optional vocabulary lists: `caps` (strings, §4.1/§4.3/§8) and `definitions` (objects, §5.2). They add no framing: a reader that does not know a field ignores it, and each list is validated where it is consumed. An absent list is not the same as an empty one where semantics say so: absent `definitions` means no instances, absent `caps` means no advertised capabilities.

## 4. Message types

Every message carries `"v": 1`. A message with a different `v` is answered with `error` code `proto_mismatch` and dropped; the server additionally closes the connection (a client answers, so the diagnosis travels before the close).

### 4.1 `hello` (GH → Blender)

Sent once per connection, first.

```json
{"type":"hello","v":1,"client":"Stageloom 0.9.1","app":"0.9.1","doc":"Panels.gh",
 "doc_units":"Millimeters","caps":["blocks/2","handshake/1"],
 "stages":[{"key":"panelize-3f9a","enabled":true,"has_stage_in":true,"has_stage_out":true}]}
```

- `caps` (optional, additive) is an array of capability strings. A reader
  ignores capability strings it does not know. Absence means the client
  advertises none; it never means "try it and see". This client advertises
  `blocks/2`, which means it reads multi-part definition entries (§5.2), and
  `handshake/1`, which means it sends `app` and understands `welcome` and
  `version_mismatch` (§4.7, §8). The field is not identity and takes no part
  in the geometry, output or request hashes.
- `app` (optional, additive) is the plugin's semantic version
  (`MAJOR.MINOR.PATCH`). A peer that advertises `handshake/1` must send a
  valid `app`; Blender applies the compatibility policy in §8 before it
  accepts any claimed stage key. A legacy peer without `handshake/1` keeps
  the existing shims, connects with a visible warning, and receives no
  `welcome`.
- `stages` lists every key with a Stage In or Stage Out component in the document, with its key and an `enabled` flag that is `true` while at least one enabled half claims it. A key whose components are all disabled stays listed with `enabled: false`.
- `has_stage_in` (optional, additive) is `true` when at least one **enabled** Stage In component claims the key. `false` means the stage has no enabled Stage In (absent or disabled): it is a **generator**, ignores inbound geometry and is driven entirely by its Params. A reader that does not know the field treats its absence as unknown and keeps whatever mode it has saved.
- `has_stage_out` (optional, additive) is `true` when at least one **enabled** Stage Out component claims the key. `false` means the stage has no enabled Stage Out (absent or disabled): it is a **one-way consumer**: its Stage In still receives geometry, but nothing answers, so Blender must not wait for or apply a response. Absence means unknown; a reader keeps its saved two-way behavior. GH republishes `hello` when either effective capability changes, including when a component's **Enabled** input changes.
- Compatibility: an older GH sender still reports presence-only `has_stage_out: true` for a disabled Stage Out; a new Blender cannot distinguish that from a genuinely enabled Stage Out and keeps the saved two-way behavior (upgrade the plugin for the effective-capability fix). New GH sends `false`, which older Blender versions that know the field already treat as one-way. No capability string is needed because a `false` value is understood by existing readers and an absent field keeps the old behavior.
- `doc` is the document's file name. It is for display only.
- A connection's `hello` claims its `stages` keys for that connection session. Blender validates the claim set atomically: a key may have only one live owner. If any claimed key is already owned by another live session, Blender answers with `error` code `duplicate_stage` naming the key, closes the new connection, and leaves the existing owner's document, capabilities and stages unchanged. Distinct keys from multiple connections are isolated per session.

### 4.2 `schema` (GH → Blender)

Sent after `hello`, and again whenever a Param component's declaration changes.

```json
{"type":"schema","v":1,"stage":"panelize-3f9a","params":[
  {"id":"6f1c…guid…","label":"Radius","type":"float",
   "default":2.0,"min":0.0,"max":10.0,"step":0.01,"values":[],"group":"Shape"}]}
```

- `type` is one of: `float`, `int`, `bool`, `vector3`, `color`, `value_list`, `text`.
- `values` is used only for `value_list`: the entries offered as a dropdown in Blender (a list of strings). The parameter value is the index into that list, so the wire value is an integer.
- `id` is a GUID generated once per Param component. It never changes, so keyframes survive renames.
- `default` is the fallback value, not part of the declaration identity: a graph can drive it and republish a different value on every solve, so Blender does not treat that as a schema change. Labels, types, groups, ranges, steps and value lists still count as declaration changes.
- `min`, `max` and `step` are header numbers and must be finite (§3). A sender neutralises a non-finite value instead of emitting it: non-finite `min`/`max` becomes `null` (the bound is omitted), and a non-finite `step` falls back to the parameter's default step. A non-finite bound or step never aborts schema publication.
- Removed parameters are omitted from later `schema` messages. Blender moves their keys to the orphan list. It does not delete them.

### 4.3 `request` (Blender → GH)

```json
{"type":"request","v":1,"stage":"panelize-3f9a",
 "rid":"sha256:…","nonce":0,
 "params":{"6f1c…guid…":2.5,"0b7e…guid…":3},
 "geom":{"mode":"full","hash":"sha256:…"},
 "units":"m","space":"stack-local","caps":["blocks/2"],
 "sections":[ … ]}
```

- `caps` (optional, additive) is the same capability list as `hello` (§4.1).
  Blender advertises `blocks/2` on every request. The field is negotiation
  only: it is excluded from the request ID and every geometry hash, and a
  peer that does not know it ignores it. Absence means the sender advertises
  no capabilities; a sender that needs multi-part definitions then uses the
  warned fallback in §8.
- `params` maps parameter `id` to a value cast to the schema type before encoding: floats as JSON numbers, ints as integers, bools as `true`/`false`, vectors and colors as arrays of three numbers, value lists as integers (the index), text as strings.
- `attributes` (optional) lists the attribute sections the request carries (§5.1). It is present only with `sections`, so a `ref` request never carries it.
- GH pins the complete solve input for a requested key — `rid`, params and held geometry — when its solve batch begins. A newer request may replace the accepted request while that solve is running, but it does not change the in-flight inputs or start a second solve concurrently; the latest queued request per key is solved in the next batch after the current solution ends. The answer still carries the pinned snapshot's `rid`.
- `geom.mode` is `full` or `ref`.
  - `full`: `sections` carries the geometry (§5). `hash` is the geometry hash. It replaces the accepted request state and held geometry for the stage, including after an earlier refusal.
  - `ref`: `sections` is empty. `hash` names geometry GH already holds for this stage. GH validates the ref against its held geometry before accepting the request: a served ref publishes its new `rid`/params with the reused geometry. If GH does not hold that geometry, it answers `unknown_ref` for that `rid`, does not accept the refused `rid`/params, invalidates the held geometry, and answers no solve for the stage under any `rid` until Blender resends `full`. A later `ref` is refused the same way.
- `units` is always `m`. GH converts to and from document units.
- `space` is always `stack-local`. The geometry is in the stack object's local coordinates.

### 4.4 `response` (GH → Blender)

```json
{"type":"response","v":1,"stage":"panelize-3f9a","rid":"sha256:…",
 "out_hash":"sha256:…","status":"ok","error":null,
 "warnings":[{"code":"subd_creases","message":"creases transferred as tags; semi-sharp and vertex creases are not available"}],
 "counts":{"meshes":1,"subd":0,"curves":0,"points":0,"approximated_curves":0},
 "sections":[ … ]}
```

- `rid` echoes the request's `rid`. It names the immutable solve snapshot the answer's inputs came from, so a newer request arriving mid-solve cannot relabel this answer; if Blender has already superseded that rid, it drops the stale answer by the normal §6.4 rule. For a GH-initiated change (a slider upstream of Stage Out moved), `rid` is the last one received for that stage.
- `status` is `ok` or `error`. An `error` response has no sections, and `error` holds `{"code": …, "message": …}`.
- `out_hash` identifies the output. Blender compares it for equality and never recomputes it (see §6.3).
- `geom` (optional, additive) carries `{"topology": "<token>"}` when the response has any `mesh.*` or `subd.*` group. The token identifies the topology of every mesh helper the response writes: the base mesh/SubD group and each `idef.<i>.<part>.*` definition geometry group, by group name, vertex element count and raw `face_counts`/`face_indices` bytes, under the base or definition index/part. It deliberately excludes positions, colours, creases, attributes, curves, points, definition names and response order. Blender may reuse a helper's existing polygons and loops when the stored token equals this one and the vertex/face/loop counts agree; positions, colours, creases and attributes are still written. A changed token rebuilds every mesh helper in that response, and an absent or malformed field takes the verified path. The token is opaque to consumers, is not part of `out_hash`, and is never present on an error response.
- `attributes` (optional) lists the attribute sections the response carries (§5.1), exactly like a request's.
- `warnings` carries every loss or approximation, each with a code and a message. Blender shows them in the stage status and logs them.
- An n-gon with holes or slits cannot travel as one wire polygon; the sender emits its underlying faces and reports an `ngon_holes` warning instead of dropping the inner boundary.
- A mesh with coincident single-precision corner locations (common Boolean debris Blender accepts) is carried through unchanged rather than dropped. On Stage In a double-precision Rhino carrier preserves the single-precision coordinates and keeps the block definition usable while a Grasshopper component warning names the affected mesh; Stage Out reports a `geometry_invalid` warning.
- A sender skips a null curve, or a curve with neither a polyline nor a NURBS representation, and reports it as `curve_skipped`; `curve_sampled` is only for a curve that was actually sent as a sampled polyline.

### 4.5 `ping` / `pong`

Reserved for a future application-level keepalive; not sent or answered in v1.
Liveness is the WebSocket layer's keepalive (§2).

```json
{"type":"ping","v":1,"t":1234.5}
{"type":"pong","v":1,"t":1234.5}
```

`t` is echoed unchanged.

### 4.6 `error`

```json
{"type":"error","v":1,"code":"unknown_ref","message":"no geometry for hash","stage":"panelize-3f9a","rid":"sha256:…"}
```

`stage` and `rid` are optional.

**Error codes**

| Code | Meaning | Sender's recovery |
|---|---|---|
| `proto_mismatch` | `v` differs | Answer, drop the frame; the server closes the connection |
| `bad_frame` | Header or sections inconsistent | Drop the message, log |
| `unknown_stage` | Stage key not present in the document | Show error on the stage |
| `unknown_ref` | `ref` for geometry GH does not hold; GH invalidates its held geometry and stops answering that stage until `full` arrives | Blender resends `full` |
| `duplicate_stage` | A new connection's `hello` claims a key owned by another live connection | Refuse that `hello` naming the key, close the new connection; the existing owner and its state stay unchanged |
| `version_mismatch` | A `handshake/1` peer is older than the add-on's compatibility floor, or sent a malformed `app` | Refuse before claiming stages, close the connection, show the cause in the Blender panel and Grasshopper; GH stops retrying until reload or endpoint change |
| `gh_solve_failed` | The GH document raised an error during solve | Keep last good output, show the message |
| `too_large` | Message exceeds the size limit | Reject |

### 4.7 `welcome` (Blender → GH)

Sent only after Blender accepts a `hello` that advertised `handshake/1`, before
any `schema`, `request` or other frame on that connection. Legacy clients
never receive it, so adding the message type cannot disturb them.

```json
{"type":"welcome","v":1,"app":"0.9.1"}
```

- `app` is the add-on's semantic version (`MAJOR.MINOR.PATCH`).
- On an accepted handshake, the two app versions decide whether the connection
  connects silently (identical versions) or carries a persistent warning in
  both UIs that behavior may differ (see §8). A plugin that receives no
  `welcome` before another valid frame infers a legacy add-on and warns too.
- A plugin that receives a malformed or incompatible `welcome` treats it as a
  terminal `version_mismatch`: it shows the cause and stops reconnecting.

## 5. Sections

**Generated tables.** The dtype table, the fixed geometry-hash section order,
the attribute-type vocabulary (§5.1), the warning codes (§4.4), the codec error
codes (§4.6) and the fixture inventory (§9) are generated from
[`protocol/sections.json`](../protocol/sections.json) into
`blender/stageloom/core/_protocol_tables.py` and
`grasshopper/src/core/ProtocolTables.generated.cs`. Change the source and run
`scripts/generate-protocol-tables`; `scripts/check-protocol-tables` fails when a
generated file or the fixture directory list drifts.

Sections come in two groups. Plain meshes use `mesh.*`. SubD cages use `subd.*`. A message can contain both. Names, dtypes, and shapes are fixed:

| Name | dtype | Shape | Meaning |
|---|---|---|---|
| `mesh.verts` | f32 | [N,3] | Positions |
| `mesh.face_counts` | u32 | [F] | Vertices per face (3, 4, or more) |
| `mesh.face_indices` | u32 | [sum of face_counts] | Vertex indices |
| `mesh.colors` | u8 | [N,4] | Optional active colour attribute, folded per vertex (RGBA) |
| `mesh.crease_edges` | u32 | [E,2] | Optional edge vertex pairs |
| `mesh.crease_values` | f32 | [E] | Crease value per edge in `mesh.crease_edges` |
| `subd.verts` | f32 | [N,3] | SubD control cage positions |
| `subd.face_counts` | u32 | [F] | Vertices per cage face |
| `subd.face_indices` | u32 | [sum of face_counts] | Cage vertex indices |
| `subd.crease_edges` | u32 | [E,2] | Optional edge pairs |
| `subd.crease_values` | f32 | [E] | Crease value per edge: 1.0 crease, 0.0 smooth (D2) |
| `crv.points` | f32 | [M,4] | x, y, z, weight |
| `crv.counts` | u32 | [C] | Points per curve |
| `crv.types` | u8 | [C] | 0 poly, 1 Bezier, 2 NURBS |
| `crv.orders` | u8 | [C] | NURBS order (0 for other types) |
| `crv.knots_mode` | u8 | [C] | 0 normal, 1 endpoint, 2 Bezier (NURBS only) |
| `crv.cyclic` | u8 | [C] | 0 or 1 |
| `pts.positions` | f32 | [P,3] | |
| `pts.radii` | f32 | [P] | Optional per-point radius; absent defaults to 0.01 |
| `pts.colors` | u8 | [P,4] | Optional RGBA |

Rules:
- A section is present only if it has data. Absent sections mean "none".
- `*.face_indices` length equals the sum of the matching `*.face_counts`.
- Curve `crv.points` length equals the sum of `crv.counts`.
- Blender sends `subd.*` for a mesh its stack object flags as SubD (the `gh_subd` marker, §6 of the plan). A plain mesh with faces sends `mesh.*`; a face-less mesh uses the wire rule below.
- A Blender mesh with no faces is a wire network: each loose edge travels
  as one two-point `crv.*` polyline, and vertices with no edge travel as a
  `pts.*` point cloud. Loose edges and vertices beside a face mesh use the
  same path; the faces stay `mesh.*`. The exporter never sends a face-less
  `mesh.*` group.
- `pts.radii` is optional for legacy peers: when absent, a receiver resets
  every point to Blender's default radius `0.01`. Current senders include it
  for every non-empty point cloud, including all-zero radii, so authored zero
  radii stay explicit. A sender without a native radius channel (Rhino's
  `PointCloud`) emits the `0.01` default explicitly.
- `mesh.colors` is the native active-colour channel, one u8 sRGB RGBA entry
  per vertex. A `POINT`-domain active colour attribute maps directly; a
  `CORNER`-domain active colour attribute is folded to one value per vertex,
  with the last loop referencing each vertex winning (deterministic in
  Blender's loop order). Writing `mesh.colors` creates or replaces the active
  `Col` attribute as `POINT`/`BYTE_COLOR`, so per-corner variation does not
  survive this native channel. Blender sends only the active colour attribute
  through `mesh.colors`; every other named colour attribute travels through
  §5.1 and is not duplicated natively. To carry per-corner variation, keep the
  active native channel on a `POINT` colour attribute and store the corners in
  a different named generic `CORNER` colour attribute, which preserves its
  domain and per-corner values intact.
- `pts.colors` is the native point-colour channel, one RGBA entry per point in
  the same u8 sRGB mapping as `mesh.colors`. A sender merges coloured point
  clouds and uncoloured points into one `pts` group by giving uncoloured points
  opaque white (`255,255,255,255`), so every point has one colour entry. Native
  point colours travel only through `pts.colors`, never as a duplicate generic
  `pts` attribute; other named point attributes still use §5.1.
- `subd.colors` does not exist in v1.
- `i32` is the signed 32-bit dtype, four bytes per element. It exists for Blender's signed `INT` attribute type.

### 5.1 Attributes

Attributes are per-element named arrays attached to one geometry group. Each
attribute contributes one `attr.<i>.values` section plus one entry in the frame's
`attributes` header list:

```json
{"group":"mesh","name":"panel_id","domain":"FACE","type":"INT",
 "components":1,"count":2,"section":"attr.0.values"}
```

- `group` is the geometry group it belongs to: `mesh`, `subd`, `crv`, or `pts`.
- `name` is the attribute's name; `type` is Blender's attribute vocabulary:
  `FLOAT`, `INT`, `BOOLEAN`, `STRING`, `FLOAT_VECTOR`, `FLOAT2`, `FLOAT4`,
  `FLOAT_COLOR`, `BYTE_COLOR`, `QUATERNION`, `FLOAT4X4`, `INT8`, `INT16_2D`,
  `INT32_2D`. Allowed domains depend on the group: `POINT`, `EDGE`, `FACE`,
  `CORNER` for `mesh`/`subd`; `POINT` for `pts`; `CURVE`, `EDGE`, `POINT`,
  `CURVE_POINT` for `crv` (`CURVE_POINT` is the curve-local storage form of a
  per-point list). An unknown group/domain/type is a malformed descriptor that
  is noted and skipped.
- `components` is the values per element, `count` the elements. The section dtype
  follows from the type: `f32` for floats and compound types, `i32` for
  `INT`/`INT8`/`INT16_2D`/`INT32_2D`, `u8` for `BOOLEAN` (0/1) and `BYTE_COLOR`.
- **Generic attributes carry raw typed numeric values.** No implicit colour-space
  conversion is applied on either side. `FLOAT_COLOR` carries four raw `f32`
  channels exactly as Blender's attribute `color` property stores them: a value
  such as `0.5` stays `0.5` (it is not sRGB-encoded on read or decoded on
  write). Grasshopper's `GH_Colour` maps directly to and from 0–1 channels
  (`byte / 255` and `round(clamp(value, 0, 1) * 255)`) without a transfer curve;
  `GH_Colour` is an 8-bit `System.Drawing.Color`, so its component round trip
  quantises to bytes rather than changing colour space. `BYTE_COLOR` carries
  raw `u8` values as Blender's `color_srgb` bytes, also with no transfer. Only
  the native `mesh.colors` / `pts.colors` channels in §5 are explicitly
  sRGB-encoded `u8` and convert between Blender scene-linear `FLOAT_COLOR`
  values and sRGB.
- STRING adds an `attr.<i>.offsets` section (u32 byte lengths, one per string);
  `attr.<i>.values` is the concatenated UTF-8 bytes.
- The list is present only when its sections are: no geometry, no attributes.
- Platforms map what they can natively. Blender carries the active colour
  attribute and the edge creases through `mesh.colors` / the crease sections, and
  everything else through this format; Rhino attaches each attribute to the
  geometry object (UserDictionary), so it rides along with duplication and
  transforms.
- For `group: "crv"`, `domain: "CURVE"` means one value per curve and
  `domain: "POINT"` means one value per curve point. The wire is a flat array;
  `crv.counts` gives the per-curve point shape. A reader slices the point values
  into one list per curve, so four curves with N points each yield four lists of
  N values, not one flat list of 4N. For `group: "pts"`, `domain: "POINT"` is
  one list for the point cloud.
- A Blender wire mesh maps its EDGE attributes to `group: "crv"`,
  `domain: "CURVE"` (one value per edge/curve) and its POINT attributes to
  `group: "crv"`, `domain: "POINT"` (two values per edge, in edge order `a, b`).
  Vertices with no edge map to `group: "pts"`, `domain: "POINT"`.

**Semantic validation (consumer side).** Framing (header, section table, item
sizes and declared byte counts) is the codec's job; the fixed geometry groups
above have a second, semantic validation boundary before any geometry is
mutated. Both Blender's response apply path and the C# conversion/attribute/
instance code enforce the same rules. Blender uses a vectorized NumPy predicate
for typed wire/numpy arrays (falling back to the pure-Python reference validator
for plain sequences or to report the exact error) and validates the whole
response once before the geometry writers run:

- Every known geometry section must carry its table dtype exactly (no NumPy
  coercion), its fixed shape/count relationship, and complete groups: mesh/SubD
  `verts` is xyz triples, each face count is `>= 3`, `face_counts` sums to
  `face_indices`, every index is in range and no face repeats a vertex; curve
  points are xyzw, counts sum to points, per-curve flags/orders/types are in
  range and weights are finite and positive; point positions are xyz triples
  with matching radii and RGBA colours. A malformed group is a `bad_frame`
  (a classified stage error on Blender) and is never partially applied.
- Instance rows are all-or-nothing. `inst.ref_def` must be `u32` and
  `inst.transforms` `f32` with a whole number of 16-float rows; the two sides
  must hold the same row count. A missing half, wrong dtype, unaligned
  transforms or mismatched length is reported and contributes **no** rows
  (every row is dropped, never truncated to the shorter side).
- Attribute descriptors are validated from their fields and data. A descriptor
  whose `definition`/`part` is invalid, or whose `section`/`offsets` namespace
  does not match that definition/part, is a `bad_frame` (§5.2). A correctly
  targeted descriptor with malformed fields or data (unknown/missing
  group/name/type/domain/section/count, components not matching the type,
  wrong value dtype, count not matching the section or target domain, missing
  or malformed STRING offsets, invalid UTF-8) is reported as a note and
  skipped, matching C# `AttributeStore.Attach`; a valid neighbour in the same
  frame still attaches. Duplicate attribute names on one target follow the C#
  dictionary rule (the later descriptor wins).
- `protocol/validation-cases.json` holds shared valid/malformed vectors for
  geometry, row pairs and descriptor handling, checked by both the Python
  core suite and the C# instance/grammar suite.

**Atomic application (Blender side).** Validation and preparation (dtype/shape
checks, array conversions, mesh-topology decisions, instance-row
decomposition and attribute parsing) finish before any live Blender datablock
is modified. The commit phase then runs under a snapshot of the stage's
helpers, definition collections and helpers, row clouds and node group. If
any writer or definition/node-group operation raises, every earlier mutation
is rolled back: updated mesh/curve/point/attribute data is restored, definitions
and row clouds removed earlier in the apply are recreated (with their helpers,
data, links and custom properties), newly created plumbing is removed, and the
node group is restored in place. `applied_out_hash` and `applied_topology` are
advanced only after the whole commit succeeds. Same-hash repair applies through
the same path; a failed repair restores the exact helper/definition/node-group
state visible before that repair (including any channel that was already
missing) and leaves the prior `applied_out_hash`/`applied_topology` untouched.
Same-topology mesh writes snapshot only their mutable channels (positions,
native colour, creases and generic attributes) instead of copying topology,
keeping the repeat-apply fast path cheap.

### 5.2 Instances

Instances are Blender's instance rows (a `GeometrySet`'s instances component) and
Rhino's block instances. A frame's rows reference *definitions* - reusable
geometry - carried in the same frame, so one definition crosses once however
many rows use it. Nesting is a DAG: a definition's own rows reference other
definitions in the same table by index.

The header carries the definition table, one entry per definition, in index
order:

```json
"definitions": [{"name":"Tree","parts":2}, {"name":""}]
```

- `name` is a display name and may be empty. It is not identity: definition
  identity is content-based on each side, and the whole list partakes in the
  geometry and output hashes as `definitions` (§6.1, §6.3), so a rename is not
  silent.
- `parts` is optional and defaults to `1`. It is a positive integer: `N` is the
  number of parts the definition is made of. An entry with `parts: 1` is the
  same definition as one with `parts` absent, so a single-part definition may
  omit it.
- **Single-part namespace (`parts` absent or `1`).** Definition `i`'s geometry
  is a complete §5 section group prefixed `idef.<i>.`: `idef.0.mesh.verts`,
  `idef.0.crv.points`, and so on, with the same names and dtypes. Attribute
  descriptors for definition `i` carry `"definition": i` and their sections are
  prefixed too: `idef.<i>.attr.<j>.values` (with `.<j>.offsets` for STRING).
  This is the original v1 form and is byte-for-byte unchanged.
- **Multi-part namespace (`parts` > `1`).** Each part `p` in `0..N-1` is a
  complete §5 section group prefixed `idef.<i>.<p>.`: `idef.0.0.mesh.verts`,
  `idef.0.1.crv.points`, and so on. An attribute on a part carries
  `"definition": i` and the new `"part": p`, and its sections use the same
  prefix: `idef.<i>.<p>.attr.<j>.values` (plus `.<j>.offsets` for STRING).
  `part` is absent on a single-part attribute descriptor and required on a
  multi-part one; it must match the section prefix. A part may be empty,
  exactly like an empty definition.
- A definition uses **one** namespace. A multi-part definition never has a
  single-part geometry or attribute section, and a single-part definition never
  has an `idef.<i>.<p>.*` section. Definition-level rows are the exception that
  stays outside the part namespaces (next bullet).
- Rows are `inst.ref_def` (u32, `[R]`) and `inst.transforms` (f32, `[R,16]`):
  one definition index and one 4x4 matrix per row. Both sections are
  all-or-nothing; `inst.ref_def` length is `R` and `inst.transforms` length is
  `R*16`. A missing half, wrong dtype, unaligned transforms or mismatched pair
  length is reported and drops **all** rows; it is never truncated to the
  shorter side.
- Definition `i`'s own nested rows are `idef.<i>.inst.ref_def` /
  `idef.<i>.inst.transforms`, referencing other definitions in the table. They
  stay at definition level for a multi-part definition too: there is no
  `idef.<i>.<p>.inst.*`.
- The matrices are row-major (`m[row][col]`); a point transforms as a row vector
  (Rhino's `Transform` convention), so the translation sits in the fourth column
  - elements 3, 7 and 11, as in `[1,0,0,tx, 0,1,0,ty, 0,0,1,tz, 0,0,0,1]`.
  Blender's matrices are column-major in memory, so Blender transposes each
  matrix on read and write.
- Absent `definitions` means no instances. A definition with no geometry
  sections is a legal empty definition and still occupies its index.
- A definition index outside the table is a `bad_frame` (checked by the
  consumer-side rules below).

```mermaid
flowchart TB
    H["header.definitions: [{name: 'Tree', parts: 2}, {name: 'Box'}]"]

    subgraph Top["Top-level frame"]
        Base["base geometry sections: mesh.*, crv.*, pts.* and attr.*"]
        Rows["inst.ref_def + inst.transforms<br/>one definition index and 4x4 matrix per row"]
    end

    subgraph D0["definition 0: multi-part (parts = 2)"]
        P0["idef.0.0.*<br/>part 0 sections and attributes"]
        P1["idef.0.1.*<br/>part 1 sections and attributes"]
        N0["idef.0.inst.ref_def + idef.0.inst.transforms<br/>definition-level nested rows"]
    end

    subgraph D1["definition 1: single-part"]
        S1["idef.1.*<br/>sections and attributes"]
    end

    H --> Top
    H --> D0
    H --> D1
    Rows --> D0
    Rows --> D1
    N0 --> D1
```

**Definition validation (consumer side).** These rules are semantic, so they are
checked where the table is consumed (the GH → Blender apply path and the
Blender → GH instance builder), not by the generic section codec:

- `definitions` is an array of objects; `name` is a string and `parts`, when
  present, is a JSON integer `>= 1` (a boolean is not an integer).
- Definition and part indices in section names are canonical decimal tokens:
  ASCII digits, `0` or a non-zero-leading decimal, within the signed 32-bit
  range. A leading zero such as `idef.00.*` or `idef.0.01.*` is malformed, not
  an alias for the canonical index; Blender rejects the frame as a `bad_frame`
  before any geometry is applied, and Grasshopper rejects the definition when
  planning instances instead of normalizing the token.
- Every `idef.<i>.*` section has `i < len(definitions)`; every part fragment
  `p` is an integer with `p < parts`. A section name that does not parse is
  rejected rather than skipped.
- Every value in `inst.ref_def` and in each `idef.<i>.inst.ref_def` is
  `< len(definitions)`. References are forward or backward within the flat
  table; there is no ordering requirement.
- An attribute descriptor's `definition`, and for a multi-part definition its
  `part`, match the section prefix it names.
- A mixed namespace, a part outside `0..N-1`, an out-of-table index or a
  malformed entry is a `bad_frame`. A cycle among definition rows is rejected
  with a warning (never by recursing forever). Dropping the bad part silently
  is not allowed.
- Descriptor field/data errors inside a correctly targeted descriptor (unknown
  group/type/domain, components/count mismatch, missing section/offsets,
  malformed STRING) are noted and skipped per attribute, not fatal to the
  frame; valid neighbours and geometry still apply.
- Multi-part output (`parts > 1`) requires the peer to have advertised
  `blocks/2` in `hello`/`request`; without it the sender falls back as §8
  describes.

### 5.3 Objects, collections and materials (`objects/1`)

Capability `objects/1` (advertised by Grasshopper in `hello` and Blender in
`request` like `blocks/2`) adds three optional header tables. A sender emits
them only when its peer advertised the capability; old peers ignore them and
absent tables mean legacy mode. Unknown keys inside records are preserved on
round trip.

**Collection record** (`collections[i]`):
`ids` (platform → native ID map), `name`, ordered `parents`, `children`
(collection-table indices) and `objects` (object-table indices).

**Object record** (`objects[i]`):
`ids` (platform → native ID map; empty for GH-created objects), optional
`origin` (same map shape: provenance), `name`, optional `materialized_as`
(the actual Blender datablock name), optional `transform` (16 finite numbers,
same row-major layout as `inst.transforms` with translation in elements 3, 7
and 11, in metres), ordered `collections` (collection-table indices), derived
`primary_path` (ordered collection display names), `kind` (`geometry` or
`instance`), `geometry` (`"base"` or `{"definition": i, "part": p}`),
`instance` (`{"definition": i}`), and ordered `slots` (material-table indices,
`null` for an empty slot). A malformed `transform` (not 16 finite numbers) is
a `bad_frame`.

**Base object transform.** The optional `transform` on a base geometry
object record carries the Blender stack object's world transform (the wire
sections themselves remain stack-local, §4.3). Stage In applies it to the
base `ModelObject` geometry (and its native frame) and composes it onto
top-level instance rows for document placement; definition member geometry
and nested rows remain local to their definitions. Stage Out maps top-level
document-world geometry and top-level instance rows back to stack-local with
the inverse of the request's base transform before replying. The readable
attachment also exposes the raw values as `stageloom.transform`. Absent or
identity means no extra placement.

**Readable collection paths.** Rhino objects have one native layer, which
Stage In sets from `primary_path`. The readable `stageloom.path` UserText
lists every collection path of the object in one string: each membership is
`Root::Child::...`, and multiple memberships are separated by `;` (the
primary path first, duplicates removed). The full ordered `collections` table
and index list remain the lossless round-trip source.

**Material record** (`materials[i]`):
`ids`, `name`, `viewport_color` (raw scene-linear RGBA from Blender's
`Material.diffuse_color`), PBR subset `base_color`, `metallic`, `roughness`,
`alpha`, `emission_color`, `emission_strength`, and an open `passthrough`
object. Wire colours are raw linear RGBA; Rhino's byte/sRGB boundary converts
explicitly through `core/colors.py` and `core/ColorSpace.cs`, pinned by the
shared `protocol/color-vectors.json` vectors (alpha is linear, RGB is sRGB).

Blender native IDs are `<TYPE>:<ID.full_name>` (`OBJECT:Chair`,
`COLLECTION:Furniture`, `MATERIAL:Red`); Rhino uses native GUIDs. Blender's
`session_uid` is never written on the wire.

**Optional row-object sections.** `inst.object` (u32, one per row) and
`idef.<i>.inst.object` (u32) align with `inst.ref_def` / `idef.<i>.inst.ref_def`
and index the `objects` table; `0xFFFFFFFF` is the explicit "no object record"
sentinel (for a bare collection placement with no object identity). A present
section is all-or-nothing with its row pair: wrong dtype, wrong length or an
out-of-table object index is a `bad_frame` where the table is consumed. Absent
means legacy rows.

**Per-element material assignment.** Optional `mat.<j>.indices` sections
(scoped as `idef.<i>.<p>.mat.<j>.indices` or
`idef.<i>.mat.<j>.indices`) carry a u32 material-slot index per element
(default slot 0) with an optional `material_indices` header list:

```json
{"group":"mesh","domain":"FACE","count":1,"section":"mat.0.indices"}
```

A descriptor follows the attribute rules for `definition`/`part` targeting and
namespace matching. `group` is `mesh`, `subd`, `crv` or `pts`; domain is
`FACE` for mesh/SubD, `CURVE` for curves and `POINT` for point clouds.
Malformed individual descriptors are noted and skipped; a namespace mismatch
is `bad_frame`. These sections and descriptors are only interpreted when
`objects/1` is in use.

**Primary path.** Collection records form a DAG. The derived primary path of
an object is the shallowest root path (a collection with no parents), ties
broken by collection-table traversal order and then native ID. Cycles and
out-of-range indices are `bad_frame`.

**Stage names.** Blender datablocks a stage creates are named
`<display name>-<stage key>` with Blender's normal `.001` collision fallback.
A helper records its `origin`; Stage In normalizes helper provenance back to
the original authored identity, retaining the actual helper name in
`materialized_as`.

## 6. Identifiers, hashes, and apply rules

### 6.1 Geometry hash (Blender only)

SHA-256 over the canonical section list:

```
for section in [sections in the order of §5 table, only those present]:
    update(name as UTF-8) ; update(0x00) ; update(raw little-endian bytes)
```

Prefixed with `sha256:` and hex-encoded. Computed with numpy on the Blender side. Never a hash of a file.

**Attributes take part.** When the frame carries attributes, their descriptor list (§5.1) is hashed as one extra entry named `attr.descriptors`, holding the canonical JSON of the list. Section names are index-based (`attr.0.values`), so without the descriptors a renamed attribute would hash identically and the stage would silently keep the old name.

**Objects and materials take part.** When present, the `objects`,
`collections`, `materials` tables and `material_indices` descriptor list hash
as synthetic entries named `objects`, `collections`, `materials` and
`mat.descriptors` (canonical JSON, folded with `attr.descriptors` and
`definitions` in the same sorted-extra position as §6.1's section order), so a
colour, name, membership or hierarchy edit moves the geometry hash and request
ID. `inst.object` / `idef.<i>.inst.object` hash in section order beside their
row pairs.

**Instances take part.** Definition sections (`idef.<i>.*`) hash in definition-
index order, each definition after the other, so the hash does not depend on
section order. Within a definition:

1. multi-part sections come first, in numeric part order (`0`, `1`, … `10`;
   never lexicographic `0`, `1`, `10`, `2`); inside one part, sections follow
   the §5 table order;
2. definition-level sections (`idef.<i>.inst.ref_def` /
   `idef.<i>.inst.transforms`) follow all parts, in §5 table order;
3. a single-part definition has no part step: its sections follow the §5 table
   order, which is the pre-multi-part behavior and produces the same hash.

`inst.ref_def` / `inst.transforms` hash in the §5-order after the top-level
geometry sections. Attribute sections (`attr.<j>.*`, or `idef.<i>.<p>.attr.<j>.*`
inside a part) follow the known geometry groups of their scope, sorted by name,
which is their index order. Definition and part indices are canonical decimal
ASCII tokens (`0` or non-zero-leading digits, signed 32-bit range) and compared
numerically. A non-canonical token such as `00` or `01` is not an index and is
never normalized onto the canonical section name; the name is preserved as an
unknown name in the hash order. The `definitions` header list is hashed as one extra entry
named `definitions`, canonical JSON, for the same reason as the attribute
descriptors: a rename alone must not look like the same request. `parts` is part of that
canonical JSON, so re-cutting the same geometry into a different number of
parts changes the hash. `caps` is negotiation, not geometry, and never enters
the hash.

### 6.2 Request ID (Blender only)

SHA-256 over these fields, separated by 0x00 bytes, in this order:

1. The literal `gh-stack/rid/v1`
2. Stage key (UTF-8)
3. Canonical parameter JSON (UTF-8). Keys sorted, values cast to schema types, floats encoded by Python's `repr`.
4. Geometry hash (the string, including `sha256:`)
5. Units (`m`)
6. Space (`stack-local`)
7. Nonce as a decimal integer. Push increments it.

Prefixed with `sha256:`. GH never computes or validates request IDs. It echoes them.

### 6.3 Output hash (GH only)

SHA-256 over the response sections, in header order: name (UTF-8), 0x00, raw bytes. Prefixed with `sha256:`. Blender treats it as an opaque string. Attribute descriptors take part the same way as in the geometry hash: one extra entry named `attr.descriptors` after the sections, holding the canonical JSON of the list. The `definitions` list takes part as one extra entry named `definitions`, canonical JSON, so a renamed definition is not a silent no-op; the JSON includes `parts`, so a changed partition is visible too. The `objects`, `collections` and `materials` tables and `material_indices` descriptor list take part as synthetic entries named `objects`, `collections`, `materials` and `mat.descriptors` (canonical JSON, appended after `definitions` in that order when non-empty). Multi-part section names (`idef.<i>.<p>.*`) are hashed exactly as they travel in the header. `caps` is excluded: a capability advertisement must not change an answer's identity.

### 6.4 Apply rules (Blender)

1. A response is applied when its `stage` matches, its `rid` equals the stage's current request ID, and either its `out_hash` differs from the applied one or a channel the response owns (geometry helpers, definition helpers, native colour, creases, generic attributes, instance row clouds with `rotation`/`scale`/`child`, or the node group) is missing or structurally stale. A same-hash answer whose owned state is intact skips the apply and only reconciles the node group.
2. A response for another `rid` is a late answer to a superseded request. It is dropped, never applied and never stored.
3. A response with the current `rid` and a new `out_hash` (GH-initiated change) is applied.
4. There is no cached result to apply: the next pass for a moved request id or frame sends a new request.
5. An `error` response keeps the last good output and sets the stage to `error`. A later applied response clears the error.
6. Applying a response is atomic. If any geometry, colour, crease, curve, point, attribute, definition, instance-row or node-group write raises, the previous helpers, definitions, row clouds and node group are restored exactly and the stage's `applied_out_hash`/`applied_topology`/state are not advanced. A same-hash repair uses the same atomic path (§5).

```mermaid
flowchart TD
    R["response arrives"] --> E{"status = error?"}
    E -- yes --> KO["keep last good output; stage = error"]
    E -- no --> S{"stage matches and<br/>rid = current request?"}
    S -- no --> D["drop: answer to a superseded request"]
    S -- yes --> G{"out_hash differs from applied,<br/>or owned state missing or stale?"}
    G -- no --> N["skip apply; reconcile node group only"]
    G -- yes --> P["validate and plan the whole frame"]
    P --> C{"commit succeeds?"}
    C -- yes --> OK["advance applied_out_hash,<br/>applied_topology and state"]
    C -- no --> RB["restore helpers, definitions, row clouds,<br/>node group and prior applied state"]
    P -. "malformed frame raises first" .-> NO["no live datablock touched"]
```

## 7. Lifecycle

**Connect.** GH sends `hello` (carrying `app` and `handshake/1`), then one `schema` per stage. Blender checks the handshake before accepting any claim: an incompatible peer is refused with `version_mismatch` and closed; an accepted handshake-capable peer receives `welcome` before any request. Blender then sends the current `request` for each stage, with `geom.mode = "full"` for the first request after a connection (GH may have lost its geometry). Identical app versions connect silently; any differing compatible version or legacy peer shows the warning from §8 in both UIs.

**Steady state.** Blender sends `request`s as the stack changes. GH sends `response`s after each solve whose output changed, and `schema` when declarations change. Requests arriving during a Grasshopper solution update accepted state and coalesce into at most one next batch (latest request per stage wins); the in-flight solve keeps reading its pinned snapshot and cannot start a second solve until it ends.

```mermaid
sequenceDiagram
    autonumber
    participant G as Grasshopper plugin
    participant B as Blender add-on

    G->>B: hello (app, caps, stages, handshake/1)
    G->>B: schema (per stage)
    B-->>G: welcome (app)
    B->>G: request (geom.mode = full, per stage)
    G-->>B: response (rid, out_hash, sections)
    B->>B: apply when rid is current
    loop steady state
        B->>G: request (full when geometry changes, ref otherwise)
        G-->>B: response (when output changes)
        opt declarations changed
            G->>B: schema
        end
    end
    Note over B,G: Disconnect: stage keeps its last output<br/>GH retries with backoff from 0.5 s up to 5 s
```

**Disconnect.** Blender keeps the last good output and sets the closed session's stages to `disconnected`; other live sessions and the stages they own are unaffected. GH retries with backoff, starting at 0.5 s and capped at 5 s. No user action is needed.

**Timeouts.** A request with no response after 30 s (configurable) sets the stage to `error` with the message "timed out". The stage retries only on the next change or on Push.

**GH disabled.** A disabled Stage Out advertises `has_stage_out: false` and sends no responses; a disabled Stage In advertises `has_stage_in: false` so the stage is treated as a generator. When no enabled Stage In/Out remains, the row stays in `hello` with `enabled: false`. Toggling **Enabled** republishes `hello`, so Blender re-evaluates the stage's effective mode and wait.

**Conflicts.** Two connections that claim one stage key: the first live owner keeps the key, and the later `hello` is refused with `duplicate_stage` naming the key; the refused connection is closed without affecting the owner.

## 8. Versioning

- `v` is the protocol version. This document is version 1.
- Additive changes inside a version (new optional fields, new warning codes) are allowed. Readers ignore unknown fields.
- Breaking changes bump `v`.
- **Capabilities.** A semantic change an old peer would silently misread
  travels as an optional string in `caps`, not as a version bump. Both sides
  advertise on their first frame: GH in `hello`, Blender in every `request`.
  A reader retains the peer's list for the connection; unknown strings are
  ignored, and an absent field means "no capabilities", never "assume the
  newest".
- **`objects/1`** means the peer reads the `objects`, `collections` and
  `materials` tables, placement-object rows and the per-element material
  sections of §5.3. Without it the sender emits legacy geometry only and
  reports the metadata loss visibly.
- **`blocks/2`** means the peer reads multi-part `definitions` entries
  (§5.2). A sender emits `parts > 1` only when the peer advertised it. If it
  needs multi-part output but sees no capability, it must split the definition
  into one single-part definition per part and report a visible warning on the
  stage (or log it, for a frame with no stage). Emitting the multi-part frame
  anyway is a bug: an old peer ignores the `parts` field and the
  `idef.<i>.<p>.*` sections, so the parts collapse silently.
- The fallback is sender-side only; the wire stays v1. A receiver does not
  guess a missing `parts` from section names: `parts` absent means one part.
- `caps` is excluded from request IDs, geometry hashes and output hashes.
- **`handshake/1` and app versions.** A peer advertising `handshake/1` sends
  a semantic `app` version (`MAJOR.MINOR.PATCH`, strict ASCII digits with no
  leading zeros) in `hello`; Blender answers an accepted handshake with
  `welcome` carrying its own `app` and refuses an incompatible one with
  `version_mismatch`. The policy is forward compatible: a newer peer is
  accepted because additive fields and `caps` preserve interoperability. An
  older peer is accepted only down to two minor versions before the local
  version in the same major line (for local `M.m.p`, the same major with minor
  at least `max(0, m - 2)`). Outside that window, or with a malformed `app`, the
  pair is incompatible and refused before any stage claim. Any accepted pair
  whose versions differ — newer or older, patch included — connects with a
  persistent warning in the Blender panel and Grasshopper that behavior may
  change; only identical versions connect silently. A peer without
  `handshake/1` stays on the legacy additivity shims, connects, and is warned
  that the handshake was absent and behavior may differ. Protocol `v`
  mismatches remain hard `proto_mismatch` refusals.

```mermaid
flowchart TD
    H["hello received"] --> V{"header v = 1?"}
    V -- no --> PM["error proto_mismatch<br/>drop frame, close connection"]
    V -- yes --> HS{"caps includes handshake/1?"}
    HS -- no --> LG["legacy peer: accept with warning,<br/>no welcome, additivity shims"]
    HS -- yes --> APP{"app is valid MAJOR.MINOR.PATCH?"}
    APP -- no --> VM["error version_mismatch<br/>close, show cause in both UIs"]
    APP -- yes --> CMP{"compatible?<br/>peer newer, or same major<br/>with minor at most 2 behind"}
    CMP -- no --> VM
    CMP -- yes --> SAME{"versions identical?"}
    SAME -- yes --> OKS["welcome(app), connect silently"]
    SAME -- no --> OKW["welcome(app), accept with persistent warning"]
    LG --> CLAIMS["validate hello.stages claims atomically"]
    OKS --> CLAIMS
    OKW --> CLAIMS
    CLAIMS --> DUP{"any key owned by another live session?"}
    DUP -- yes --> DS["error duplicate_stage naming key<br/>close new connection; existing owner unchanged"]
    DUP -- no --> ACC["claim the listed keys for this session"]
```

## 9. Fixtures

`protocol/fixtures/<name>/` holds:
- `frame.bin`: the encoded frame.
- `expect.json`: the decoded header, per-section metadata (`dtype`, `shape`, `bytes`, `sha256` of the raw section bytes), the frame `sha256`, and `sections_hash` when the fixture has sections.

Both the Python and C# codecs must decode every fixture to the same values, and encode the expected values back to the same bytes (canonical header, §3). Created 2026-10-11:

- Python: `scripts/test-core`, via `blender/tests/core/test_fixtures.py`.
- C# under wine: `scripts/test-gha`, via `grasshopper/tests/console/StageloomCoreTests.exe`.
- Regenerate with `python3 scripts/make-fixtures`.

`protocol/validation-cases.json` complements the golden fixtures with semantic
valid/malformed vectors (geometry dtype/shape/count errors, row pair mismatches
and malformed attribute descriptors). `blender/tests/core/test_validation.py`
and `grasshopper/tests/console/InstanceTests.cs` both check every case.

The sixteen fixtures (named and noted in `protocol/sections.json` and checked
against the directories by `scripts/check-protocol-tables`) cover `ping`,
`hello`, `schema`, a `ref` request, a mesh request, a SubD request, a request
with a definition table, nested instance rows and a per-definition attribute, a
request and a response with a two-part definition (part namespaces, a part
attribute and a definition-level nested row), a mesh response, a mixed
mesh/curve/point response, a response with attributes (`i32`, `f32`, `u8` and a
STRING offsets section), an error response, and the `error` message. Floats in
fixtures are exactly representable in f32, so both codecs agree byte for byte
without a tolerance. The `hello` fixture predates `caps` and remains a valid
frame without it.

## 10. Changes from plan rev 2

- SubD and plain meshes use separate section groups (`subd.*` and `mesh.*`), not a flag on a single mesh. Each group has its own creases.
- `mesh.crease_edges` and `mesh.crease_values` are two sections, not one.
- The `error` message type is added. Protocol mismatches and unknown references need it.
- `unknown_ref` is added so a `ref` request can fall back to `full`.
- Blender does not verify output hashes. It compares them for equality only.
- Canonical header encoding is specified, because golden fixtures depend on it.

## 11. Changelog

- 2026-10-10: draft created for M0.
- 2026-10-11: fixtures created and verified by both codecs (M2); the `sha256:`
  prefix convention for fixture hashes is fixed; the C# header writer is
  hand-rolled canonical JSON instead of `DataContractJsonSerializer`, which cannot
  sort keys (§10's no-third-party rule still holds).
- 2026-10-12: the `choice` parameter type is renamed `value_list` and its schema
  field `choices` to `values`, because "value list" is the Grasshopper term for
  it. The fixture generator was re-run; no other change.
- 2026-10-15: attributes add §5.1 (`attr.*` sections with an `attributes` header
  list) and the `i32` dtype; the geometry and output hashes fold the descriptor
  list in as `attr.descriptors` so a rename invalidates the cache. The
  `response-attributes` fixture pins i32, `f32`, `u8` and the STRING offsets
  section through both codecs. Additive inside v1.
- 2026-10-16: instances add §5.2 (`idef.<i>.*` groups, an `inst.*` row pair and
  a `definitions` header list); the geometry hash orders definition sections by
  definition index and folds the list in as `definitions`, and the output hash
  folds it in the same way. The `request-instances` fixture pins nested rows and
  a per-definition attribute through both codecs. Additive inside v1.
- 2026-10-17: the keepalive statement in §2 matched no implementation. It now
  describes what runs - the WebSocket layer's 5 s ping / 20 s timeout - and the
  `ping`/`pong` messages are marked reserved (§4.5). A frame over the size or
  header cap, and a version mismatch, are now actually answered with the `error`
  codes §4.6 defines (`too_large`, `proto_mismatch`); a version mismatch is
  answered and dropped, the server additionally closes. Both decoders reject
  `NaN`/`Infinity` (Python-only JSON extensions), a header over the cap is
  `too_large` on both sides, and numeric validation is pinned by the
  `decoder-boundary` console cases.
- 2026-11-13: `hello.stages[]` adds the optional `has_stage_in` and
  `has_stage_out` booleans (§4.1). A stage with no Stage In is a generator: it
  ignores geometry, is driven by its Params, and its requests carry an empty
  geometry hash. A stage with no Stage Out is one-way: Blender still delivers
  geometry to its Stage In, but no response is expected. Additive inside v1;
  the existing `hello` fixture intentionally has no such fields and remains a
  valid old-version frame.
- 2026-11-16: Blender's local frame cache and `Live` toggle are removed. The wire
  is unchanged; §6.4 now drops a response for a superseded `rid` instead of
  storing it, and every frame is a live request ([ADR 0016](decisions/0016-live-only-stages.md)).
- 2026-11-16: multi-part block definitions add optional `parts` to a
  `definitions` entry and the `idef.<i>.<p>.*` namespace (§5.2), gated by the
  new optional `caps` field in `hello` and `request` with the capability
  `blocks/2` (§4.1, §4.3, §8). Single-part names and hashes are unchanged; the
  geometry hash orders parts numerically after the definition index and keeps a
  definition's nested rows last. `request-instances-multipart` and
  `response-instances-multipart` pin both directions. Additive inside v1.
- 2026-11-18: no wire change. The version, dtype, hash-order, attribute,
  warning-code, codec-error and fixture vocabularies are now generated from
  `protocol/sections.json` into both codecs ([ADR 0021](decisions/0021-generated-protocol-tables.md)).
- 2026-12-16: connection sessions and per-stage ownership make the existing
  `duplicate_stage` refusal semantics explicit (§4.1, §4.6, §7): a later
  connection claiming an owned key is refused and closed without disturbing the
  owner. Wire v1 and frame formats are unchanged ([ADR 0022](decisions/0022-connection-sessions-and-stage-ownership.md)).
- 2026-12-16: non-finite `min`/`max`/`step` in a `schema` declaration are
  invalid header numbers; a sender sends non-finite bounds as `null` and falls
  back to the default step instead of aborting publication (§4.2). Wire v1 and
  frame formats are unchanged.
- 2026-12-17: current senders include `pts.radii` for every non-empty point
  cloud, including all-zero radii; absent `pts.radii` still means the legacy
  default radius `0.01` on receive (§5). Wire v1 and frame formats are
  unchanged.
- 2026-12-17: no wire change. Grasshopper Stage Out emits a point cloud's native
  colours as `pts.colors` (including inside block definitions), matching
  Blender's native point-colour channel; uncoloured points merged with coloured
  clouds use opaque white, and generic `pts` attributes still travel through
  `attr.*` without duplicating the native channel (§5).
- 2026-12-17: no wire change. `hello.stages[]`'s optional `has_stage_in` and
  `has_stage_out` now report effective enabled capabilities: a disabled Stage
  In is a generator (`false`) and a disabled Stage Out is one-way (`false`),
  and GH republishes `hello` when **Enabled** changes. Absent fields still keep
  the saved mode; an older presence-only sender still sends `true` for a
  disabled Stage Out and keeps the old two-way path ([ADR 0023](decisions/0023-effective-stage-capabilities.md)).
- 2026-12-17: no wire change. A socket write failure is terminal for that
  connection: both sides close the failed socket and run normal session
  teardown instead of dropping the frame and keeping the link marked connected;
  GH reconnects with backoff (§2, §7).
- 2026-12-17: no wire change. Transport allocation is bounded: the WebSocket
  message cap (512 MiB) rejects before payload buffering with close code 1009,
  the codec keeps the 1 MiB header cap, Blender's incoming and outgoing queues
  are capped at 32 items / 64 MiB (with one up-to-cap frame allowed when
  empty), and decoded sections use compact stdlib arrays (§2).
- 2026-12-17: no wire change. GH validates an inbound request before replacing
  accepted state. A refused `ref` keeps the last accepted `rid`/params as
  history only, invalidates the held geometry, and suppresses all answers for
  that stage until a `full` request arrives; the `unknown_ref` error still
  tells Blender to resend in full (§4.3, §4.6,
  [ADR 0024](decisions/0024-ref-refusal-invalidates-held-geometry.md)).
- 2026-12-17: no wire change. GH captures an immutable per-key solve input
  (`rid`, params, held frame) when a request batch begins, so a request arriving
  mid-solve updates accepted state and queues the next batch (latest wins)
  without changing the in-flight solve's inputs or starting a second solve; a
  refused ref cancels that snapshot and a recovered `full` waits for its own
  batch (§4.3, §4.4, §7,
  [ADR 0025](decisions/0025-solve-input-snapshots.md)).
- 2026-12-17: no wire change. Blender's response boundary now runs one shared
  semantic validator matching the C# conversion/attribute/instance rules before
  any geometry mutation: fixed section dtypes/shapes/counts and group
  completeness, strict attribute descriptor components/count/section/offsets/
  definition validation (malformed descriptors noted and skipped, matching C#),
  and all-or-nothing instance row pairing without truncation. Shared valid and
  malformed vectors live in `protocol/validation-cases.json` and run in both
  the Python and C# suites (§5).
- 2026-12-31: `objects/1` adds the optional `objects`, `collections` and
  `materials` tables, `inst.object` / `idef.<i>.inst.object` row sections,
  `material_indices` descriptors with `mat.<j>.indices` sections, the derived
  primary collection path and the matching hash entries (§5.3, §6.1, §6.3,
  §8, [ADR 0031](decisions/0031-objects-collections-materials-protocol.md)).
  Additive inside v1; absent tables are legacy frames.
- 2026-12-19: pre-launch protocol renumbering: the protocol version is now
  `1` across headers, generated tables, golden fixtures and the request-ID
  domain (`gh-stack/rid/v1`); no framing layout changed. The same change adds
  the version handshake (§4.1, §4.7, §8): optional `hello.app` and
  `handshake/1` capability, the Blender `welcome` reply, the `version_mismatch`
  error code, and the forward-compatible two-minor-backwards policy with
  persistent warnings for differing or legacy versions. Shared compatibility
  vectors live in `protocol/compat-cases.json`.
