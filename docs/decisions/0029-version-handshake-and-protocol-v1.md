# 0029 - Version handshake and pre-launch protocol v1 renumbering

**Status:** Accepted, 2026-12-19

## Context

The wire contract was frozen as a pre-launch draft labelled protocol v2 and the
product has not launched yet. Calling the 1.0 contract v2 would carry an
accidental draft number into the compatibility promise. Separately, the
add-on and the `.gha` are released together from one version source, but an
installed pair can drift; the 1.0 plan requires a checked handshake that
reports an incompatible pair clearly in both UIs and connects a compatible pair
without ambiguity.

Protocol v1 grows additively and already negotiates semantic changes through
`caps`, so app-version compatibility needs an explicit policy rather than a
strict equality rule. The maintainer set the policy: forward compatible,
backwards only up to two minor version bumps, and always warn about potential
behavior changes.

## Decision

- **Renumber the pre-launch protocol to v1.** Headers carry `"v": 1`; the
  generated tables, golden fixtures and query-ID domain (`gh-stack/rid/v1`)
  follow. The framing layout and message shapes are otherwise unchanged.
  Breaking changes bump `v`; additive fields stay within v1 and are recorded in
  `docs/protocol.md` §11.
- **Add a version handshake inside v1, gated by the new capability
  `handshake/1`:**
  - `hello` carries the plugin's semantic version as `app`
    (`MAJOR.MINOR.PATCH`, strict ASCII digits, no leading zeros) and lists
    `handshake/1` in `caps`.
  - Blender validates `app` before claiming any stage key. An incompatible or
    malformed peer gets an `error` frame with the new code `version_mismatch`,
    its connection closes, the Blender panel keeps the cause visible, and
    Grasshopper shows a terminal version error and stops auto-retrying until
    reload or an endpoint change.
  - An accepted handshake-capable peer gets a new Blender-to-Grasshopper
    `welcome` message carrying the add-on's `app` before any request. Legacy
    clients never advertise `handshake/1`, so they never receive the new
    message type.
- **Compatibility policy (shared vectors in `protocol/compat-cases.json`):**
  - Newer peer versions are compatible (forward compatibility), because v1
    grows additively and features negotiate through `caps`.
  - Older peer versions are compatible only down to two minor versions before
    the local version in the same major line (`M.m.p` accepts same-major minor
    `>= max(0, m - 2)`). Older majors and versions below that floor are
    refused.
  - Every accepted pair with different versions — newer, older, or any patch
    difference — connects with a persistent warning in the Blender panel and
    the Grasshopper Connection component that behavior may differ. Only
    identical versions connect silently.
  - A peer without `handshake/1` stays on the existing additivity shims,
    connects, and is warned that the handshake was absent and behavior may
    differ. Legacy peers are not version-refused because an old add-on cannot
    know a new plugin's version symmetrically.
  - Wire-version mismatches remain hard `proto_mismatch` refusals and are
    reported clearly on both sides.
- **Single version source stays `blender_manifest.toml`.** Python reads the
  manifest; the C# `Compatibility.AppVersion` constant is gated by
  `scripts/check-docs` alongside the existing hello client string and the
  protocol examples. The pure policy lives in `core/compat.py` and
  `core/Compatibility.cs`.

```mermaid
sequenceDiagram
    autonumber
    participant G as Grasshopper peer
    participant B as Blender add-on

    G->>B: hello (app = peer version, caps includes handshake/1)
    alt malformed app or older than the compatibility floor
        B-->>G: error version_mismatch
        B--xB: close connection, GH stops retrying until reload or endpoint change
    else compatible
        B-->>G: welcome (app = add-on version)
        Note over G,B: identical versions connect silently,<br/>different versions add a persistent warning in both UIs
    end
    Note over G,B: a peer without handshake/1 sends no app,<br/>receives no welcome, keeps the legacy shims and is warned
```

## Consequences

- Pre-0.9 peers speak the removed v2 wire label and therefore fail with
  `proto_mismatch`; this is intended before launch and no compatibility shim
  for the draft number is carried.
- The request-ID domain change changes derived rids for old saves; a stage
  simply sends a fresh request, and `out_hash` is unaffected.
- The existing `hello` fixture remains valid with its new `v: 1` header and no
  handshake fields, proving legacy frames still decode. Handshake behavior is
  covered by both codec policy vectors and live link tests.
