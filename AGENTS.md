# Agent working rules

## Blender safety: never touch the real user configuration

Blender scripts and probes can call `bpy.ops.wm.save_userpref()` or
`read_factory_settings()`. Running `blender` directly can therefore overwrite
the developer's real `~/.config/blender/<version>/config/userpref.blend`.

- **Never run bare `blender` from the repo for tests, benchmarks or ad-hoc
  probes.** Always run `scripts/blender-sandbox ...`, which redirects
  `BLENDER_USER_CONFIG`, `BLENDER_USER_SCRIPTS` and `BLENDER_USER_EXTENSIONS`
  to a disposable temp directory and removes it on exit.
- **Never call `save_userpref()` / `save_homefile()` in a scratch script
  without an isolated sandbox.** If a probe needs persistence across two
  invocations, create one temp directory and pass
  `BLENDER_SANDBOX_DIR=/tmp/...` to `scripts/blender-sandbox` for both calls.
- Repo test scripts already isolate config: `scripts/test-blender`,
  `scripts/test-extension`, `scripts/build-extension`, `scripts/bench`,
  `scripts/scale`, `scripts/soak`, `scripts/coverage` go through the wrapper
  or an explicit temp `BLENDER_USER_CONFIG`. Keep new tooling on that path.
- `scripts/install-addon` and `scripts/install-extension` are the only intended
  commands that write the real user configuration, because the user explicitly
  asks to install. Do not use them for tests.

## Workflow

- Work issue by issue, audit the diff, run focused tests plus the relevant
  quick gate, commit, push, and wait for GitHub Actions to pass before moving
  on. Keep `KNOWN_ISSUES.md` and `docs/protocol.md` current.
