# 0028 - Generic attributes carry raw typed numeric values

**Status:** Accepted, 2026-12-17.

## Context

Grasshopper writes `GH_Colour` values as direct 0–1 channels, and Blender's
generic `FLOAT_COLOR` attributes read and write the raw `color` property.
The native `mesh.colors` / `pts.colors` channels instead travel as explicit u8
sRGB, with Blender's native `FLOAT_COLOR` converted from scene-linear on read.
The protocol did not say which behaviour generic `FLOAT_COLOR` attributes
intended, leaving an open Low known issue and a risk that one side would add an
sRGB transfer that the other did not.

## Decision

- **Generic `attr.*` attributes are raw typed numeric values.** Every §5.1
  type carries its wire dtype's numbers without an implicit colour-space
  conversion. `FLOAT_COLOR` is four raw `f32` channels: Blender reads and
  writes the attribute's `color` property unchanged (never `color_srgb`), and
  Grasshopper stores/passes direct 0–1 channels through `AttributeStore`.
  Generic `BYTE_COLOR` is the raw `u8` byte channel (Blender `color_srgb`
  bytes; Grasshopper `byte / 255` direct), also without a transfer.
- **The grasshopper components map colours directly, not through sRGB.**
  `AttributeValues.Flatten` encodes `GH_Colour` as `channel / 255.0`;
  `ToGoos` encodes raw 0–1 back with `round(clamp(value, 0, 1) * 255)`.
  Because `GH_Colour` wraps an 8-bit `System.Drawing.Color`, values not
  representable as a byte quantise at that component boundary; the
  `AttributeStore` record itself keeps the incoming `f32` doubles exactly.
- **Native colour channels stay sRGB u8.** `mesh.colors` and `pts.colors` are
  unchanged: Blender reads `BYTE_COLOR` directly through `color_srgb` and
  converts scene-linear `FLOAT_COLOR` to sRGB before quantisation, and writes
  the native channel as `BYTE_COLOR` `color_srgb`. Grasshopper's mesh and
  point-cloud native colour paths pass `Color` bytes directly.
- **No new conversion.** No generic attribute path gains a colour-space
  conversion; the only transfer remains the existing native channel mapping.

```mermaid
flowchart LR
    subgraph Generic["Generic attr.* attribute"]
        BG["Blender raw color channels"] -->|"no transfer"| WG["wire values: raw f32 or u8"]
        WG -->|"direct 0-1 mapping"| GG["Grasshopper AttributeStore;<br/>GH_Colour quantises to bytes at the component edge"]
    end
    subgraph Native["Native mesh.colors / pts.colors"]
        BN["Blender FLOAT_COLOR, scene-linear"] -->|"sRGB transfer + quantise"| WN["u8 sRGB RGBA"]
        WN --> GN["Grasshopper Color bytes"]
    end
```

## Consequences

- A generic `FLOAT_COLOR` channel of `0.5` round-trips as `0.5` on both sides
  and is never sRGB-encoded (not `~0.735`). Generic colours look different
  from native colours unless a sender intentionally pre-converts them; the
  native active colour channel remains the surface for display-referred
  colour.
- `docs/protocol.md` §5.1 states the rule explicitly.
- Focused coverage:
  `blender/tests/headless/test_attributes.py::AttributeIOTests.test_generic_float_color_stays_raw_while_native_converts_to_srgb`,
  the existing
  `blender/tests/headless/test_geometry_io.py::SectionRoundTripTests.test_float_color_native_reads_scene_linear_as_srgb`,
  `grasshopper/tests/console/AttrTests.cs::CheckFloatColorStaysRaw` and
  `grasshopper/tests/console/ComponentTests.cs::RunAttributeColourTests`.
