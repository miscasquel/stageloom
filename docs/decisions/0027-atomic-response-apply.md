# 0027 - Atomic response application

**Status:** Accepted, 2026-12-17.

## Context

Issue #13 made the response boundary reject malformed geometry, descriptors
and row targets before touching Blender, but the write phase still applied
geometry, native colour, creases, curves, points, generic attributes,
definition removals/creations, row clouds and the node group one group at a
time. A failure in a later group could leave earlier helpers or definitions
updated, and definitions or clouds removed earlier were not restored. Same-hash
channel repair runs through the same write path, so a failed repair had the
same half-applied state.

## Decision

- **Plan and prepare before commit.** `_response_plan` validates the complete
  frame and derives every group, definition part, attribute target and row
  summary. The apply path additionally decomposes every row cloud before the
  snapshot/commit starts. Writers convert colours, creases, point arrays and
  attribute values before their first live mutation.
- **One stage snapshot around the commit.** `engine/apply_rollback.py` captures
  the stage's base helpers, definition collections/helpers, row clouds and node
  group metadata immediately before the commit. Existing datablocks are backed
  up with copy-on-write datablock copies for removals, clears, rebuilds,
  curves, points and clouds. A same-topology mesh write (proven by the existing
  topology token and element counts) instead snapshots only the channels it
  mutates: vertex positions via the position attribute's bulk path, native
  colour, crease and generic attributes. Unchanged empty helpers cost only
  object-shell metadata.
- **Rollback restores the visible namespace.** On any exception the snapshot
  restores helper data, recreates removed definition collections/helpers and
  their row clouds with original names, links, custom properties and values,
  removes newly created helpers/collections/clouds/node groups, and restores
  the node group in place from a snapshot copy (re-linking Object Info targets
  by captured name after removed objects are recreated). The node-group builder
  also keeps its own backup so direct `nodes.ensure_group` failures are atomic.
- **Commit only publishes on success.** `applied_out_hash`, `applied_topology`,
  warnings, stats and the applied heartbeat are written by the message handler
  only after `_apply` returns. A failed repair restores the exact state visible
  before the repair (including channels that were missing) and keeps the prior
  applied state. The same-hash non-repair node-group reconciliation is guarded
  by the same node-group snapshot/restore.
- **Bounded hot-path cost.** No new full-data copies are made on the 100k
  in-place writer path, which bypasses the snapshot in the direct geometry
  benchmark; the repeated instance apply keeps its copy-on-write definition
  topology untouched by using the channel snapshot for the mesh helper.

```mermaid
flowchart TD
    R["response header and sections"] --> P["plan and prepare:<br/>validate complete frame, derive geometry groups,<br/>definition parts, attributes and row clouds"]
    P --> S["snapshot stage:<br/>helpers, definition collections and helpers,<br/>row clouds, node group"]
    S --> C["commit writers"]
    C --> OK{"all writers succeed?"}
    OK -- yes --> PUB["publish applied_out_hash,<br/>applied_topology, warnings and state"]
    OK -- no --> RB["rollback snapshot: restore helpers, definitions,<br/>clouds and node group; keep prior applied state"]
    P -. "malformed frame raises before commit" .-> NO["no live datablock touched"]
```

## Consequences

- A response apply or same-hash repair that raises leaves the previous helpers,
  definitions, clouds, node group and stage applied state exactly as before;
  deleted definitions are restored and new ones cleaned up.
- The commit still calls the existing public writer functions, so faults
  injected into `sections_to_*`, colour/crease/attribute writers, row-cloud
  writers, `helpers.remove_definition`/`remove_cloud` or `nodes.ensure_group`
  roll back through the same path.
- Headless coverage in `blender/tests/headless/test_apply_rollback.py` injects
  failures at mesh, base mesh after definitions, curves, points, native mesh
  and point colour, creases, generic attributes (including an intra-writer
  partial failure), definition parts, instance-row writes/removals, definition
  removal, removal followed by a later failure, node-group rebuild, same-hash
  repair and same-topology channel snapshots, asserting full state equality
  and no backup datablock leaks, plus successful applies after failure.
- Row-cloud decomposition, attribute conversion and mesh/point/crease writer
  conversions are hoisted ahead of their live writes, so malformed inputs are
  still rejected without mutation even when a writer is called directly.
