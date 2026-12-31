# The Stageloom working loop

What this shows: a mesh object in Blender driven by a Grasshopper definition,
as a stage in its modifier stack, with a parameter you can edit in Blender.

```mermaid
flowchart LR
    subgraph Blender["Blender"]
        Obj["Cube<br/>Stageloom · Demo (stage)<br/>Bevel (native, optional)<br/>Stageloom Stage scene: helpers"]
    end
    subgraph GH["Rhino 9 / Grasshopper"]
        direction LR
        SI["Stage In"] --> Scale["Scale"] --> SO["Stage Out"]
        Param["Param"] --> Scale
    end
    Obj <-->|"WebSocket · 127.0.0.1:59130"| GH
```

## What is deliberately not here yet

- A Rhino Brep or surface is meshed on the way out (warned); Blender has no
  B-rep. A Blender surface object cannot hold a stage (it cannot take a
  Geometry Nodes modifier); convert it to a mesh first.
- There is no separate Preview operator: a stage's output is its modifier, so
  the viewport and render toggles are the preview switch. Freeze, Pull, Bake
  stage, Clear Bake, Key all and Purge orphans live in the Stageloom panel and
  the Diagnostics section.
- Every stage is live: playing or scrubbing asks Grasshopper again, and a
  disconnected stage keeps its last output. For offline frames, **Bake stage**
  writes the selected stage's output into its native Geometry Nodes Bake node,
  freezes its upstream chain and triggers plus freezes each downstream
  dependent on its one-frame answer; only the selected stage gets bake data.
  **Clear Bake** deletes only that stage's bake and releases the freezes it
  created, returning them to live Grasshopper.
- The `Param` component takes a **Key** input, which ties the parameter to its
  stage.
- Text parameters have a plain field (not animatable, by design). A value-list
  parameter (Type 5) draws a dropdown; its output is the selected index.

## Geometry kinds

- **Stage In** outputs one generic `Geometry` list: the mesh, the SubD cage,
  curves, and points, in that order. One wire carries everything the stage
  returns, mixed kinds included.
- **Stage Out** takes one generic `Geometry` input: mesh, curve, point cloud, SubD,
  or Brep. Everything is converted to the protocol's sections.
- **SubD** is a control cage with edge-crease tags. Toggle the SubD button in
  a mesh stage's header (the Subdivision Surface modifier icon) and Blender
  sends `subd.*` for that stage; the GH side builds a SubD from the cage and
  applies the tags. Each stage has its own flag. Semi-sharp and vertex creases
  are not available from RhinoCommon, and the stage says so.
- **Curves** are exact by construction: `MakePiecewiseBezier` splits them into
  single rational Bezier spans, each of which Blender holds exactly as a NURBS
  spline with its weights. Poly, NURBS of any order 2–6, Blender Bezier splines,
  circles, ellipses, and arcs of any angle all round-trip exactly. Only curves
  the split cannot carry (degree above 5, periodic) are fitted with cubic
  Beziers and warned with the measured deviation (D3).
- **Points** arrive as one point cloud per stage, which is the geometry that can
  carry point colours and attributes. Use **Point Cloud Points** (Stageloom tab)
  to explode it into a point list.
- **Attributes** are Blender's named attributes (any type, any mesh domain:
  floats, ints, booleans, strings, vectors, colours, quaternions, matrices).
  They travel with the geometry both ways: put one on a base mesh (Mesh
  properties → Attributes) and Stage In lists its name on the `Attributes`
  output, **Attribute Get** reads its values in Grasshopper; **Attribute Set**
  attaches one the graph computed, and Stage Out writes it back into the helper
  mesh. The active colour attribute and the edge creases keep their native
  Blender channels. If `Attribute Get` cannot find a name it lists what the
  geometry does carry.

## Setup

```
scripts/build-extension        # builds dist/stageloom-<version>.zip
scripts/install-extension      # installs and enables the extension in Blender

grasshopper/build/build-gha.sh # builds Stageloom.gha
grasshopper/deploy/deploy.sh   # installs it into the Grasshopper Libraries
```

For development, `scripts/install-addon` symlinks the working tree instead and
unpacks the declared `websockets` wheel beside it. The add-on appears as **Stageloom**
in Blender's Preferences > Add-ons. The panel is in the 3D viewport sidebar
(**N**) under the **Stageloom** tab. The server starts with the add-on on port
59130 (add-on preferences; 9130 through 0.2.2, where BlenderKit sits).

## The loop

1. **Blender.** Select the default cube. In the Stageloom panel press **Add Stage**.
   A stage appears named `stage.000` (the next free number is used elsewhere),
   hidden helper objects (one per
   geometry kind, in the dedicated **Stageloom Stage** scene's `Stageloom Stage Data`
   collection, so your own scene stays clean) and a Geometry Nodes modifier named
   `Stageloom · stage.000`. The name field in the stage card is editable; it is
   also the Grasshopper key.

2. **Grasshopper.** In Rhino, open Grasshopper. From the **Stageloom** tab place:
   - one **Stage In**
   - one **Stage Out**
   - one **Param**

   Wire them:
   - `Stage In.Geometry` → `Scale.Geometry`
   - `Scale.Geometry` → `Stage Out.Geometry`
   - `Param.Value` → `Scale.Factor`

   Put a **Panel** on the canvas containing the stage name text, and connect that
   Panel to `Stage In.Key`, `Stage Out.Key` and `Param.Key`. The Param defaults
   are fine as they are: label `parameter`, type 0 (float), and Default left
   hidden (it falls back to 1.0), with no min/max until you give one.

3. **Watch Blender.** Within a tick the stage goes to `ok`, the object shows the
   scaled mesh, and the panel gains a **Scale** slider. Drag it: the mesh follows.
   Edit the base mesh (in Edit Mode): the new geometry goes over on the next tick.

4. **Native modifiers still compose.** Add a Bevel modifier after `Stageloom · Stage`:
   it acts on the GH output.

### What happens on the wire

The same loop, as frames on the one WebSocket (`R1`, `R2`, `R3` stand for
request IDs and `H1`, `H2`, `H3` for output hashes):

```mermaid
sequenceDiagram
    autonumber
    participant B as Blender add-on
    participant G as Grasshopper plugin

    Note over B: Select the cube and press Add Stage<br/>stage.000 modifier and helpers created
    G->>B: hello (client/app versions, caps, stages)
    G->>B: schema (Param "parameter": float)
    B-->>G: welcome (app)
    B->>G: request R1, geom.mode = full (cube mesh)
    G->>G: Stage In → Scale → Stage Out
    G-->>B: response R1, out_hash H1 (scaled mesh)
    B->>B: apply to stage.000, stage shows ok

    Note over B: Drag the Scale slider
    B->>G: request R2, geom.mode = ref (parameter only)
    G-->>B: response R2, out_hash H2
    B->>B: apply H2

    Note over B: Edit the base mesh in Edit Mode
    B->>G: request R3, geom.mode = full (new mesh)
    G-->>B: response R3, out_hash H3
    B->>B: apply H3
```

## What to watch for (the point of the demo)

- Does the panel tell you what you need? (state, name, where to copy it, errors)
- Is the parameter slider where you expect it, and does dragging feel immediate?
- Does the stage behave like a modifier (enable/disable, order, delete)?
- What is confusing or missing for a real workflow?
