# 0030 - Grasshopper component Read() parameter migration

**Status:** Accepted, 2026-12-19 (0.9 compatibility work)

## Context

Grasshopper documents store a component's parameters with the document. A
component saved before an output or parameter was added loads with the older
parameter list, so a later `SolveInstance` writing a newly declared name throws
(`Parameter "X" does not exist`). Stage In carried a `HasOutput("Attributes")`
guard that skipped that one write; the 1.0 compatibility work needs old
components to gain newer parameters and outputs without being rebuilt.

Grasshopper's classic component archive stores `param_input` and
`param_output` chunks by index and `GH_ComponentParamServer.Read` binds them to
the current constructor declarations in index order. A migration therefore
cannot only append parameters after `base.Read` when an old archive might carry
a different declaration list; insertion order has to be aligned before
deserialization, and the loaded declarations have to be reconciled after it.

## Decision

- Add `MigratingComponentBase : GH_Component` with a `Read()` template:
  1. **Align before deserialization.** For classic components, read the saved
     parameter names from the archive's `param_input`/`param_output` chunks.
     Arrange the fresh constructor declarations so the saved names appear in
     the saved order, discarding current declarations the document did not
     have. This binds each saved chunk to the correct parameter and avoids
     Grasshopper's second-failure `Output parameter chunk is missing. Archive
     is corrupt` path. The variable-component layout uses Grasshopper's
     `ParameterData` chunk and is left to Grasshopper here.
  2. **Deserialize normally** with `base.Read(reader)`.
  3. **Reconcile declarations after reading.** Compare the loaded lists with a
     fresh instance of the same component type. Missing current inputs and
     outputs are inserted at their declared positions, preserving the relative
     order and identity of every saved parameter. Each new parameter comes from
     the fresh declaration instance, carrying its current name, nickname,
     description, access, optional flag and default persistent data.
- Existing saved parameters keep their instance GUIDs, persistent data and
  wires. `Params.OnParametersChanged()` is called when a declaration is added.
- `StageloomComponentBase` derives from `MigratingComponentBase`; Stage In,
  Stage Out and Param inherit the registration lifecycle from it, and the
  components without a registration lifecycle (Point Cloud Points, Attribute
  Get/Set and Connection) derive directly from `MigratingComponentBase`.
- **Param is dynamic.** Its optional inputs are the saved visibility state, not
  declarations missing from an old document. `ParamComponent` overrides
  reconciliation to enforce only its fixed `Key, Label, Type` prefix and its
  `Value` output, keeping the saved optional list exactly as the user left it.
  Its `IGH_VariableParameterComponent` archive is the `ParameterData` layout,
  so the classic pre-alignment is skipped for it.
- **Declarations stay in one place.** A fresh instance of the component type
  supplies the schema; there is no hand-maintained current-schema table or
  migration version constant. Adding a parameter to a Register method
  automatically makes older documents gain it on load. Removing or renaming a
  parameter remains a separate breaking change, not a migration.
- Retire `StageInComponent.HasOutput` and write `Attributes` unconditionally.

```mermaid
flowchart TD
    A["old component loads from a document"] --> B["Read(): inspect saved<br/>param_input / param_output names from the archive"]
    B --> C["align fresh constructor declarations<br/>to the saved names and order"]
    C --> D["base.Read(reader)<br/>binds saved chunks to matching parameters"]
    D --> E["reconcile with a fresh instance:<br/>insert missing current inputs/outputs at declared positions"]
    E --> F["saved parameters keep GUIDs, data and wires"]
    E --> G["new parameters carry current metadata and defaults"]
    A -. "Param component:<br/>classic pre-alignment skipped" .-> P["fixed Key, Label, Type prefix + Value;<br/>saved optional input list kept"]
```

## Consequences

- Old Grasshopper documents gain new declared parameters and outputs on load
  with their existing data and IDs intact; no document rebuild is required.
- New declarations work whether they were appended or inserted between
  existing declarations; the saved order is aligned before reading and the
  missing declarations are inserted at their canonical positions afterward.
- Param documents keep collapsed or expanded input lists and never have hidden
  optional inputs silently restored.
- `grasshopper/tests/console/ComponentTests.cs` covers a legacy Stage In
  archive missing `Attributes`, a custom old archive with a new input inserted
  in the middle and a new output, save/re-read identity round trips, the Param
  fixed-prefix rule, and zero archive-corrupt notes from the migration path.
