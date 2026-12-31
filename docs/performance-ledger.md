# Performance ledger

**Status: current through objects/1 implementation (2026-12-31), including the
refreshed 2026-12-31 reference baseline.**
Historical task-by-task records remain in git history and the release notes in
[`../CHANGELOG.md`](../CHANGELOG.md).

## Reference baseline

| Field | Value |
|---|---|
| Reference processor | AMD Ryzen 7 7700X 8-Core Processor |
| Reference platform | Linux-7.4.0-6-cachyos-x86_64-with-glibc2.44 |
| Reference Blender | 5.3.0 |
| Reference Python | 3.13.13 |
| Gate | `scripts/bench-baseline` (3 sequential runs, fastest p50/p95 per metric) |
| Stored baseline | `benchmarks/results/2026-12-31-linux.json` (`aggregate: best run`) |
| Raw evidence | `benchmarks/results/2026-12-31-linux-run1.json`, `…-run2.json`, `…-run3.json` |
| Superseded baseline | `benchmarks/results/2026-11-17-linux.json` (pre-T8/T12) |
| C# microbench | `benchmarks/results/2026-11-17-linux-csharp-t8.json` |
| Scale evidence | `benchmarks/results/2026-11-19-scale.json`, `benchmarks/results/2026-11-22-scale.json`, `benchmarks/results/2026-12-19-scale.json`, `benchmarks/results/2026-12-29-scale.json`, `benchmarks/results/2026-12-31-scale.json` |
| Soak evidence | `benchmarks/results/2026-11-19-soak.json` (1 h), `benchmarks/results/2026-12-19-soak-quick.json` (smoke), `benchmarks/results/2026-12-29-soak-quick.json` (smoke), `benchmarks/results/2026-12-31-soak-quick.json` (smoke) |

The 2026-12-31 baseline was taken from three clean solo runs; the stored value
is the fastest per-run p50/p95 for each metric. It refreshes the reference
after the T8/T12 performance work (all 26 gated deltas against the 2026-11-17
baseline were improvements, ranging from -17.77% to -98.98%). The per-run
values and pooled samples are recorded in the baseline for audit.

## Rule

> A regression above **5% on any metric fails**. A regression of 0–5% is allowed
> only when the same task reports a quantified offsetting gain (another
> benchmark metric, code-size reduction, test/runtime, or a documented
> correctness/simplicity benefit) and the audit accepts the trade. A regression
> without an offsetting gain is a failure, not a trade-off.

The threshold is not widened for any metric. Exactly +5% passes; anything above
fails. Metrics are the gated set in `benchmarks/baseline.py`; exclusions and
their reasons are in `benchmarks/README.md`. The baseline is machine-specific:
another processor, OS, architecture, Blender or Python prints
“NOT COMPARABLE” and is not a green claim.

## Current verification

**objects/1 implementation (2026-12-31).** Added `objects/1` metadata tables,
extraction/apply/reconciliation, Grasshopper object/material components and
explicit Rhino projection/readback on the refreshed 2026-12-31 baseline.
Legacy benchmark paths stay unchanged (the benchmark peer does not advertise
`objects/1`, so metadata extraction/apply is not exercised by the gate).
`scripts/scale` passed **38/38** structural checks in **4.486 s** with **498.9
MiB** peak RSS (`benchmarks/results/2026-12-31-scale.json`); `scripts/soak
--quick` passed **39 cycles** in 20 s with **362.5 MiB** peak RSS
(`benchmarks/results/2026-12-31-soak-quick.json`). Core tests are **180** (up
from 171), Blender headless **593** (up from 582), the golden fixtures are
**16** (up from 14), and the C# suites include the metadata/colour vectors and
new component checks. The full local gate `scripts/check-all` passed **12/12 steps** in **205.2 s**
with the stored 2026-12-31 best-of-three baseline enforced and not rebuilt;
`scripts/bench-baseline` passed **26/26** checks. Most gated metrics
improved (`pipeline.100k.extract_ms` -2.35% p50, `apply_fresh_ms` -1.07% p50,
`playback.frame_ms` -1.17% p50, `multistage.settle_ms` -0.79% p50); the worst
positive delta was +4.02% p95 on `instances.13x.apply_repeat_ms`, inside the
0–5% allowance and offset by the broad improvements plus the metadata/style
capability and legacy path isolation. No metric exceeded +5%.

**0.9.1 full gate (2026-12-29).** The correctness-patch tree passed **26/26**
with the 2026-11-17 best-of-three baseline enforced and not rebuilt, in
**192.8 s** (12/12 gate steps). All 26 gated deltas were improvements (the
smallest was -17.01% p50 on `roundtrip.full.settle_ms`), and no metric exceeded
+5%. The run covered **171 core**, **582 Blender** and **922 C#** checks plus
the ten-case fixture-runner negative proof, the fourteen golden fixtures,
shared validation vectors and the two fixed-seed 10,000-case frame fuzz
campaigns. Coverage measured **91.84%** core (90% floor) and **85.97%**
engine/geometry (80% floor).

**0.9.1 scale and smoke (2026-12-29).** `scripts/scale` passed **38/38**
structural checks in **3.746 s** with **516.5 MiB** peak RSS on the release
tree; the report is `benchmarks/results/2026-12-29-scale.json`.
`scripts/soak --quick` passed **39 cycles** in 20 s with 371.9 MiB peak RSS
(`benchmarks/results/2026-12-29-soak-quick.json`); the one-hour soak evidence
remains the 2026-11-19 run below.

**0.9.0 full gate (2026-12-19).** The 1.0 release-candidate tree passed
**26/26** with the 2026-11-17 best-of-three baseline enforced and not rebuilt,
in **185.4 s** (12/12 gate steps). All 26 gated deltas were improvements (the
smallest was -18.18% p50 on `roundtrip.full.settle_ms`), and no metric exceeded
+5%. The run covered **171 core**, **580 Blender** and **918 C#** checks plus
the ten-case fixture-runner negative proof, the fourteen golden fixtures,
shared validation vectors and the two fixed-seed 10,000-case frame fuzz
campaigns. Coverage measured **91.84%** core (90% floor) and **85.98%**
engine/geometry (80% floor).

**0.9.0 scale and smoke (2026-12-19).** `scripts/scale` passed **38/38**
structural checks in **3.573 s** with **510.4 MiB** peak RSS on the release
tree; the report is `benchmarks/results/2026-12-19-scale.json`.
`scripts/soak --quick` passed **40 cycles** in 21 s with 0 invariant failures
(`benchmarks/results/2026-12-19-soak-quick.json`); the one-hour soak evidence
remains the 2026-11-19 run below.

**0.8.2 full gate (2026-12-18).** The release tree passed **26/26** with the
2026-11-17 best-of-three baseline enforced and not rebuilt, in **192.0 s**.
All 26 gated deltas were improvements (the smallest was -18.18% p50 on
`roundtrip.full.settle_ms`). The run covered **166 core**, **566 Blender** and
**880 C#** checks, the fourteen golden fixtures, shared validation vectors and
the two fixed-seed 10,000-case frame fuzz campaigns. Coverage measured **91.36%**
core (90% floor) and **85.40%** engine/geometry (80% floor).

**T12 batch writes (2026-11-22).** Vectorized instance-row and crease-edge
writes reduced 10k-row instance repeat apply from 81.88 to 8.40 ms p50, first
apply from 84.30 to 11.97 ms, and 100k-edge crease write from 42.94 to 5.38 ms.
These are ungated diagnostics: the 13-row gate stays unchanged. The re-run is
in `benchmarks/results/2026-11-22-scale.json`.

**Scale and soak (2026-11-19).** `scripts/scale` exercised 200 stages, 100,000
triangles and 10,000 instance rows with 38/38 structural checks in 4.58 s and
524.0 MiB peak RSS. `scripts/soak` completed 10,238 cycles in 3,600.2 s with
0 invariant failures, 0 unclassified exceptions, 30/30 native bake cycles and
15 reconnects (RSS 368.6 → 399.0 MiB). The soak’s native bake is Blender’s
headless Geometry Nodes bake, not native Rhino acceptance.

## C# parameter/schema baseline (ungated)

`scripts/bench-gha` measures the pure C# JSON/parameter/section-decode layer.
It excludes RhinoCommon/Grasshopper allocation, Stage In conversion,
publication and the solve.

| Metric | Before p50 / p95 | T8 p50 / p95 | Delta p50 / p95 |
|---|---:|---:|---:|
| `frame_decode` (100k-triangle frame) | 0.4556 / 0.5167 ms | 0.0050 / 0.0055 ms | -98.9% / -98.9% |
| `frame_mesh_arrays` (decode + typed sections) | 0.9210 / 1.0338 ms | 0.4434 / 0.4684 ms | -51.9% / -54.7% |
| `section_floats` (151,875 f32) | 0.1699 / 0.1879 ms | 0.1675 / 0.1740 ms | -1.4% / -7.4% |
| `section_u32` (200,704 u32) | 0.2202 / 0.2368 ms | 0.2156 / 0.2221 ms | -2.1% / -6.2% |
| `schema_signature` (100 params) | 0.7596 / 0.7748 ms | 0.7501 / 0.7771 ms | -1.3% / +0.3% |
| `schema_frame` (100 params) | 0.8043 / 0.8233 ms | 0.7964 / 0.8084 ms | -1.0% / -1.8% |

The result is `benchmarks/results/2026-11-17-linux-csharp-t8.json`.

**Rhino/GH-only paths deliberately not measured here:** `Conversion.BuildMesh`
and `MeshSections` need RhinoCommon geometry; `Publication.SendPublication`
needs a `GH_Document`/connected `LinkConnection`; `InstanceEmit`'s document
lookup needs a Rhino document. The local wine harness has no RhinoCore and the
console suites print their native skips.

| Metric | p50 | Unit |
|---|---:|---|
| `format_double` (representative corpus) | 23800.200 | ns/value |
| `cast.float` / `json.float` | 13.680 / 6.316 | ns/value |
| `cast.int` / `json.int` | 24.424 / 6.030 | ns/value |
| `cast.bool` / `json.bool` | 22.734 / 5.952 | ns/value |
| `cast.vector3` / `json.vector3` | 48.282 / 46.542 | ns/value |
| `cast.color` / `json.color` | 52.168 / 46.368 | ns/value |
| `cast.value_list` / `json.value_list` | 33.068 / 6.028 | ns/value |
| `cast.text` / `json.text` | 30.794 / 6.444 | ns/value |
| `schema_signature` (100 params) | 0.776 | ms/encode |
| `schema_frame` (100 params) | 0.823 | ms/encode |

## Updating after a task

1. Run `scripts/bench-baseline` alone on a quiet machine. It must be green
   before the task is accepted.
2. Record the gate result, the worst positive delta and any offsetting gain in
   the task or release notes; keep the detailed per-metric numbers in the report
   files where needed.
3. A delta of 0–5% needs a quantified offsetting gain; a delta above 5% is
   rejected. Do not widen the threshold or exclude a metric to make it pass.
4. If a new hot path is added, add it to `METRICS` as gated (with tests) and
   rebuild the baseline from three new solo runs.
5. If a metric is genuinely sub-millisecond or one-shot, add it as ungated with
   a written reason, as `benchmarks/baseline.py` does now.
