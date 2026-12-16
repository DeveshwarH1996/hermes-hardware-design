# Maintaining this plugin

Read this before changing anything. It is the standing context for whoever
(human or agent) maintains the project.

## Where things live

- Public repo: https://github.com/DeveshwarH1996/hermes-hardware-design
- Working clone / installed plugin: `~/.hermes/profiles/hardware-design/plugins/hardware-design`
  (the copy inside the `hardware-design` profile; the default profile's
  `~/.hermes/plugins` folder holds no copy of this plugin)
- Catalog entry PR: https://github.com/NousResearch/hermes-agent/pull/169002
  (adds `plugin-catalog/hardware-design.yaml`, pinned to an exact commit)

## Before claiming anything works

Run all three and paste the real output into the PR or issue:

```bash
python3 tests/smoke_test.py
hermes plugins validate .
hermes plugins doctor .
```

For tool changes, also run `kicad_verify` against a real KiCad project in the
relevant mode and report the measured results. CI runs the smoke tests on
Python 3.10–3.13 for every push and PR; never report it green without checking
`gh run list` yourself.

## Design rules

- No third-party Python dependencies without a strong reason.
- The plugin never modifies a design, never suppresses ERC/DRC findings, and
  never invents measurements, stock or compliance claims.
- Tool handlers return JSON strings and never raise into the agent loop.
- Geometry checks must degrade honestly when `pcbnew` is unavailable.
- Keep hooks fast and idempotent; `pre_tool_call` failures fail closed, so a
  bug in the gate can block someone's work. Test the gate both ways.

## Release process

1. Merge the change, CI green.
2. Bump `version` in `plugin.yaml` and update `requires_hermes` if a newer
   Hermes feature is used.
3. Commit and push, then run `hermes plugins validate . --install-deps` at that
   exact commit.
4. Open a catalog PR updating `plugin-catalog/hardware-design.yaml`: set `sha`
   to the new full 40-character commit and `version` to the new version, and
   re-pin any `docs_url`/screenshot URLs that embed the old sha. Catalog CI
   clones the repo at that pin and validates it.
5. Never force-push away a pinned commit; the catalog delists dead pins.

## Issue triage

- `good first issue`: small, well-specified, offline-testable.
- `help wanted`: needs a platform or hardware the maintainer does not have.
- Anything reported as a false positive in a verification check is a priority:
  a gate that blocks legitimate work will get the plugin disabled.
- Close issues with the commit that fixed them and the test output.

## Handoff

PCB design work itself is not this profile's job. It belongs to the default
profile's hardware workflow; this project only supplies the skills, tool and
hooks. The proposed multi-agent kanban workflow is documented in
`docs/team-automation.md` and tracked in issue #5.
