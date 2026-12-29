# Stageloom compliance record

**Status:** v0.9.1 is the current correctness patch on the 0.9.0 release
candidate for 1.0, and the compliance baseline (2026-12-29). **1.0 planning**
continues in
[`plan.md`](plan.md). Release history is in
[`../CHANGELOG.md`](../CHANGELOG.md) and the GitHub releases; performance
verification is in [`performance-ledger.md`](performance-ledger.md).

## Current audit

| Item | State | Evidence |
|---|---|---|
| G1 `network` / `online_access` | **Closed** | `server.py` gates `start()`; the operator re-checks; `blender/tests/offline/run.py` proves the off state and the Start recovery |
| G2 `sys.path` | **Closed** | no code path; the official wheel is the only `websockets` source and Blender installs it into `_libs` |
| G3 `files` | **Closed** | manifest; logs only (the frame cache was removed in 0.7, ADR 0016) |
| G4 `clipboard` | **N/A** | no clipboard permission requested; the stage header's SubD toggle replaced Copy stage name |
| G5 licence | **Closed** | `LICENSE` grant + copyright, manifest `SPDX:GPL-3.0-or-later`, README |
| G6 `bl_info` | **Closed** | shipped `__init__.py` has none; `scripts/install-addon` generates it from the manifest |
| S1 Blender floor | **Settled** | `blender_version_min = "5.2.0"` (5.3 is the 1.0 target); the layered-action API is the reason; 4.2 is a separate compatibility project |
| S2 tags | **Closed** | `tags = ["Geometry Nodes", "Pipeline", "Modeling"]` |
| S3 `log_level` | **Closed** | `prefs.log()` gates `[stageloom]` output |
| S5 ruff | **Closed** | `uvx ruff@0.17.2 check --output-format=concise .` passes |
| S7 dead stubs | **Closed** | none left |
| S8 wheel integrity | **Closed** | the official wheel is the only `websockets` source; its SHA-256 is pinned and verified in `scripts/build-extension` and `scripts/check-docs` |
| S9 data root | **Closed** | `bpy.utils.extension_path_user(...)`; dev fallback; override retained |
| Manifest version | **Closed** | `blender_manifest.toml` declares `0.9.1`; `scripts/version` is the single extractor used by build/install/test, and `scripts/check-docs` checks the C# hello string, compatibility `AppVersion` and protocol example |
| Packaging truthfulness | **Closed** | build/install/test fail on validator/build/install error; version-specific `dist/stageloom-0.9.1.zip`; the normalized zip is validated after rewriting |
| Reproducible artifact | **Closed** | extension zip: sorted entries, fixed `1980-01-01` timestamps/modes, preserved compression; `.gha`: Mono `csc` `/deterministic`; both SHA-256 and two-build checks (`scripts/test-reproducible`, `scripts/test-reproducible-gha`) |
| Wine deploy path | **Closed** | `grasshopper/deploy/deploy.sh` derives the user under `$WINEPREFIX/drive_c/users` (`STAGELOOM_WINE_USER` override, `Public`/`Default` skipped, zero/multiple users fail); no hardcoded user. Defaults target Rhino 9 in `~/.wine-rhino9` with Wine 12 |
| Listing assets/support | **Deferred** | icon in `docs/listing/`; screenshots pending for a later upload; support URL is listing metadata |
| Platform upload | **Deferred** | v0.9.1 ships on GitHub first; the 0.10.0 branding/theming and distribution work owns the platform decision |
| Windows-native acceptance | **Informal only** | 0.9.1 is the current patch on the release candidate published to exercise native Windows 11 / Rhino 9 testing; the maintainer and an external user have run earlier builds natively, but the recorded acceptance matrix is still the Linux/wine one and 0.9.1 makes no formal native-parity claim until it is recorded; tracked in [`plan.md`](plan.md) §5B |
| .NET framework migration | **No-go through 1.0** | C# 5/Mono and MiniWs/Json stay; [ADR 0019](decisions/0019-keep-csharp5-mono.md) |
| CI release gate | **Open for 1.0** | tracked in [`plan.md`](plan.md) §5F; CI runs core/Blender/extension/zip reproducibility, not the reference-machine benchmark, local-only C# or the local `.gha` check |

**Notes.** Manifest schema 1.0.0 has no `support` field; the support URL belongs
in the listing and README. S9 is the extension-user data directory, not the old
Linux path. The vendored `websockets` tree was deleted in 0.8.0 and the pinned
wheel is the single source ([ADR 0018](decisions/0018-official-wheel-only.md)).
The custom frame cache is gone ([ADR 0016](decisions/0016-live-only-stages.md));
the `files` permission covers logs only, and Freeze or native Bake stage is the
offline path.

## 0.9.1 release verification (2026-12-29)

`blender_manifest.toml` is the single version source and declares **0.9.1**.
The C# hello string, `Compatibility.AppVersion`, the `LinkTests` assertion,
the protocol example and the installed-version examples in
`benchmarks/README.md` and `benchmarks/live_client.py` moved with it. Protocol
v1, the fourteen golden fixtures and `out_hash` are unchanged; there is no
`.blend` migration.

```text
scripts/version                       0.9.1
scripts/build-extension               dist/stageloom-0.9.1.zip built and validated
scripts/test-reproducible             two builds PASS; zip sha256 7deb72996d3020ccd3e2ce75ad92777526c4566195ef17119feff6df63bd78a8
scripts/test-reproducible-gha         three builds PASS; .gha sha256 bc736aaebe128961ac29bcd1b3a69c9fa77c690224b9e83316bca312094a95c0
scripts/install-extension             installed and enabled 0.9.1 in Blender 5.3
scripts/test-extension                installed-extension round trip PASS
grasshopper/deploy/deploy.sh          deployed to the wine Rhino 9 Grasshopper Libraries folder
scripts/check-deployed                deployed plugin matches the build (bc736aae…)
scripts/check-all                     PASS 26/26 in 192.8 s; baseline enforced; 171 core + 582 Blender + 922 C# checks
```

The full gate ran alone on the release tree; all 26 gated deltas were
improvements (the smallest was -17.01% p50 on `roundtrip.full.settle_ms`) and
no metric exceeded +5%, with the 2026-11-17 baseline enforced and not rebuilt.
Coverage is core **91.84%** (90% floor) and engine/geometry **85.97%** (80%
floor). `scripts/scale` passed 38/38 structural checks in 3.746 s with 516.5
MiB peak RSS and `scripts/soak --quick` passed 39 cycles in 20 s with 371.9
MiB peak RSS on the same tree; the full one-hour soak evidence remains the
2026-11-19 run. Native Windows/Rhino acceptance is being exercised with 0.9.1;
the recorded matrix is still the Linux/wine one and 0.9.1 makes no formal
native-parity claim.

0.9.1 is published at
<https://github.com/miscasquel/stageloom/releases/tag/v0.9.1>. Protocol v1, the
fourteen fixtures and `out_hash` are unchanged; no `.blend` migration is
needed. The release tree is the tagged tree; `v0.9.0` and earlier tags are
untouched.

## 0.9.0 release verification (2026-12-19)

`blender_manifest.toml` is the single version source and declares **0.9.0**.
The C# hello string, `Compatibility.AppVersion`, the `LinkTests` assertion,
the protocol example and the installed-version examples in
`benchmarks/README.md` and `benchmarks/live_client.py` moved with it. Protocol
v1 is frozen; the header label moved from the pre-launch draft `v: 2` to
`v: 1`, and the version handshake and component `Read()` migration ship with
this candidate.

```text
scripts/version                       0.9.0
scripts/build-extension               dist/stageloom-0.9.0.zip built and validated
scripts/test-reproducible             two builds PASS; zip sha256 f36245b28e4aa650bce4e10cdebec956534404fc5784aee85e21875fd8607a73
scripts/test-reproducible-gha         three builds PASS; .gha sha256 13fef6262b30c7c16a7c2846f26c1db8bcbf32e2613f4270bd474d7a159d1b95
scripts/install-extension             installed and enabled 0.9.0 in Blender 5.3
scripts/test-extension                installed-extension round trip PASS
grasshopper/deploy/deploy.sh          deployed to the wine Rhino 9 Grasshopper Libraries folder
scripts/check-deployed                deployed plugin matches the build (13fef626…)
scripts/check-all                     PASS 26/26 in 185.4 s; baseline enforced; 171 core + 580 Blender + 918 C# checks
```

The full gate ran alone on the release tree; all 26 gated deltas were
improvements (the smallest was -18.18% p50 on `roundtrip.full.settle_ms`) and
no metric exceeded +5%, with the 2026-11-17 baseline enforced and not rebuilt.
Coverage is core **91.84%** (90% floor) and engine/geometry **85.98%** (80%
floor). `scripts/scale` passed 38/38 structural checks and `scripts/soak
--quick` passed 40 cycles on the same tree; the full one-hour soak evidence
remains the 2026-11-19 run. Native Windows/Rhino acceptance is being exercised
with 0.9.0; the recorded matrix is still the Linux/wine one and 0.9.0 makes no
formal native-parity claim.

## 0.8.2 release verification (2026-12-18)

`blender_manifest.toml` is the single version source and declares **0.8.2**.
The C# hello string, the `LinkTests` assertion, the protocol example and the
installed-version examples in `benchmarks/README.md` and
`benchmarks/live_client.py` moved with it. There is no protocol, fixture or
`out_hash` change.

```text
scripts/version                       0.8.2
scripts/build-extension               dist/stageloom-0.8.2.zip built and validated
scripts/test-reproducible             two builds PASS; zip sha256 60fb848698ae5a79e0b640252b16dbe41aa2b35aa106afe840fdf1df079d2d3a
scripts/test-reproducible-gha         three builds PASS; .gha sha256 3f84af35207ba48254e99dc66757f7341b48cb5562760d0067a06c2c34268c4f
scripts/install-extension             installed and enabled 0.8.2 in Blender 5.3
scripts/test-extension                installed-extension round trip PASS
grasshopper/deploy/deploy.sh          deployed to the wine Grasshopper Libraries folder
scripts/check-deployed                deployed plugin matches the build
scripts/check-all                     PASS 26/26 in 192.0 s; baseline enforced; 166 core + 566 Blender + 880 C# checks
```

The full gate ran alone on the release tree; all 26 gated deltas were
improvements (the smallest was -18.18% p50 on `roundtrip.full.settle_ms`) and
no metric exceeded +5%, with the 2026-11-17 baseline enforced and not rebuilt.
Coverage is core **91.36%** (90% floor) and engine/geometry **85.40%** (80%
floor); C# coverage was not re-measured on this host (Mono not on PATH).

0.8.2 is published at
<https://github.com/miscasquel/stageloom/releases/tag/v0.8.2>. Native
Windows/Rhino acceptance remains **informal**; no native-parity claim is made.
The 1.0 workstreams, platform matrix and release gates are in
[`plan.md`](plan.md).
