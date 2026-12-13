# Contributing

This plugin exists because a real board build exposed checks that agents kept
skipping. The best contributions are new checks for things that actually went
wrong in your own designs, and better ways to verify them.

## Try it first

Install it, run it on a real project, and tell us what it missed or got wrong:

```bash
git clone https://github.com/DeveshwarH1996/hermes-hardware-design.git \
  ~/.hermes/plugins/hardware-design
hermes plugins validate ~/.hermes/plugins/hardware-design
hermes plugins enable hardware-design
```

Then run `kicad_verify` in each mode against your own KiCad project. False
positives, missed defects, and confusing output are all worth an issue — please
include the measured output and enough of the design context to reproduce it.

## Development setup

No third-party Python dependencies. KiCad 9 (`kicad-cli`) is only needed for the
live schematic/board gates; the offline tests run without it.

```bash
git clone https://github.com/DeveshwarH1996/hermes-hardware-design.git
cd hermes-hardware-design
python3 tests/smoke_test.py        # offline hook and package-audit tests
hermes plugins validate .          # manifest, registrations, collisions
hermes plugins doctor .            # real discovery and register() in isolation
```

All three should pass before you open a PR. For geometry work, test with a
Python that has KiCad bindings (`/usr/bin/python3` on most Linux installs).

## Ways to contribute

- **New verification checks.** Drill classes, paste apertures, via tenting,
  outline closure, net-class compliance, copper-to-edge. Prefer measured results
  over prose.
- **Better geometry probes.** The pcbnew probe is deliberately simple; more
  physical checks are welcome, as long as they report honestly when a binding or
  capability is unavailable.
- **Portability.** KiCad's Python location varies by platform. Improvements to
  discovery on macOS and Windows are very welcome.
- **Skills.** Add process lessons from your own builds, with the concrete
  failure that motivates each rule. Vague best practices are not useful.
- **Docs and demos.** Clearer examples, screenshots, or a short demo of the
  export gate.
- **Bug reports.** Especially false positives that would block legitimate work.

## Ground rules

- Never suppress ERC/DRC findings; fix the cause or document why a finding is
  genuinely non-actionable.
- Return measured results and mark anything unverified. No invented stock,
  dimensions, or compliance claims.
- The plugin is read-only with respect to designs: verification must not modify
  the board or schematic.
- Keep the plugin dependency-free unless a dependency buys something
  substantial.
- Follow the existing JSON-string handler contract and never raise into the
  agent loop.

## Pull requests

Keep them small and explain the real-world failure the change addresses. Include
the test output you actually ran. A maintainer will review; this is a young
project, so expect discussion rather than instant merges.
