# Decision records

Short records of decisions that shape the project. Format: context, decision, consequences. Numbered in order; a superseded record stays in place with its status changed.

| # | Title | Status |
|---|---|---|
| [0001](0001-own-websocket-transport.md) | Own WebSocket protocol; Portal stays separate | Accepted |
| [0002](0002-tag-only-subd-creases.md) | Tag-only SubD creases | Accepted |
| [0003](0003-approximate-and-warn-curves.md) | Approximate and warn for curves that cannot be exact | Accepted |
| [0004](0004-handoffs-removed.md) | Handoffs removed; this plan replaces them | Accepted |
| [0005](0005-local-repository.md) | Repository on the local machine | Accepted |
| [0006](0006-carried-decisions.md) | Carried decisions: no file protocol, no rhino3dm, no GhPython, GPL-3.0, extension packaging | Accepted; data root amended by 0016; vendor fallback decided against by 0018 |
| [0007](0007-github-publication.md) | Published on GitHub (public, GPL-3.0, history scrubbed) | Accepted |
| [0008](0008-simulation-style-frame-cache.md) | Simulation-style frame cache; no automatic bake operator | Superseded by 0016 |
| [0009](0009-playback-sync-and-native-stage-bake.md) | Play Every Frame sync; opt-in native stage bake | Accepted; amended by 0016 and 0026 |
| [0010](0010-selective-stage-solves-and-live-generators.md) | Selective stage solves; generator and live stages | Proposed; amended by 0016 and 0023 |
| [0011](0011-plugin-endpoint-configuration.md) | Persisted loopback endpoint for the Grasshopper plugin | Accepted |
| [0012](0012-bake-data-irreversible.md) | Bake data is irreversible; Clear Bake confirms | Accepted |
| [0013](0013-stage-key-uniqueness.md) | Stage keys/names are unique; duplicates are a strict conflict | Accepted; amended 2026-12-19 |
| [0014](0014-bake-freezes-upstream.md) | Bake stage freezes its upstream chain | Accepted; amended by 0015, 0016 and 0026 |
| [0015](0015-bake-triggers-downstream.md) | Bake triggers and freezes downstream dependents | Accepted; amends 0014; amended by 0026 |
| [0016](0016-live-only-stages.md) | Live-only stages; native bake is the offline path | Accepted; supersedes 0008 |
| [0017](0017-compatibility-shims.md) | Compatibility shims and their removal versions | Accepted; removes the test-only aliases |
| [0018](0018-official-wheel-only.md) | The official websockets wheel is the only source | Accepted; decides against 0006's vendor fallback |
| [0019](0019-keep-csharp5-mono.md) | Keep C# 5/Mono through 1.0; .NET spike no-go | Accepted |
| [0020](0020-version-source-and-reproducible-artifacts.md) | One version source; reproducible extension zip and `.gha`; derived deploy user | Accepted |
| [0021](0021-generated-protocol-tables.md) | One source for the protocol tables; generated Python/C# outputs and drift checks | Accepted |
| [0022](0022-connection-sessions-and-stage-ownership.md) | Connection sessions own stage keys and per-session metadata | Accepted |
| [0023](0023-effective-stage-capabilities.md) | Effective enabled Stage In/Out capabilities in hello | Accepted; amends 0010 |
| [0024](0024-ref-refusal-invalidates-held-geometry.md) | A refused ref invalidates held geometry until full | Accepted |
| [0025](0025-solve-input-snapshots.md) | Solve batches read an immutable input snapshot | Accepted |
| [0026](0026-topological-gate-and-bake-scope.md) | Topological gate order and bake-scoped failures | Accepted; amends 0009, 0014 and 0015 |
| [0027](0027-atomic-response-apply.md) | Response application is atomic | Accepted |
| [0028](0028-generic-attributes-carry-raw-numeric-values.md) | Generic attributes carry raw typed numeric values | Accepted |
| [0029](0029-version-handshake-and-protocol-v1.md) | Version handshake; pre-launch protocol renumbered to v1 | Accepted |
| [0030](0030-component-read-parameter-migration.md) | Grasshopper component `Read()` parameter migration | Accepted |
| [0031](0031-objects-collections-materials-protocol.md) | Objects, collections and materials protocol (`objects/1`) | Accepted |
