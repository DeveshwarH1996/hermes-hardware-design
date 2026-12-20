# hardware-design — a Hermes Agent plugin for electronics design

[![tests](https://github.com/DeveshwarH1996/hermes-hardware-design/actions/workflows/tests.yml/badge.svg)](https://github.com/DeveshwarH1996/hermes-hardware-design/actions/workflows/tests.yml)

Process lessons from a real KiCad board build, packaged so the next design starts
with them instead of rediscovering them.

The plugin does three things:

1. Ships two **skills** describing a requirements-first, independently reviewed
   hardware design process.
2. Adds a **`kicad_verify` tool** that runs ERC, DRC with schematic parity,
   pcbnew geometry checks, and fabrication-package audits, returning measured
   results instead of agent assurances.
3. Registers **hooks** that stop fabrication exports from happening without a
   fresh, recorded DRC + schematic-parity pass.

Built for [Hermes Agent](https://github.com/NousResearch/hermes-agent). Native
KiCad 9 only — no cloud service, no account, no network access at runtime.

## Try it, break it, improve it

This is a young plugin built from one real project, and it will be wrong or
incomplete somewhere. Please install it, point it at your own KiCad design, and
say what it missed. Issues and PRs are welcome — especially new checks for
defects you have actually hit, false positives that block legitimate work, and
platform fixes. `CONTRIBUTING.md` has the setup, the tests to run, and a list of
useful directions; the open issues include good starting points.

## Why this exists

On the project that produced this plugin, independent review caught defects that
the implementers' own checks had passed: a USB port recessed behind the board
edge, a 3D model intersecting the carrier, a signal trace 0.21 mm from a 5 V pad,
vias sitting inside reflow pads, and header holes too small for standard pins.
Most of those are not things DRC reports. The skills encode the process that
caught them, and the tool and hook encode the checks that should never be
skipped. See `docs/lessons-learned.md`.

## Requirements

- Hermes Agent with the native plugin system (`hermes plugins`).
- KiCad 9 (`kicad-cli` on PATH) for the schematic/board gates.
- A Python with KiCad bindings (`pcbnew`) for geometry checks — on Linux this is
  usually `/usr/bin/python3` from the distribution's KiCad package. If it is
  missing, DRC still runs and the geometry section reports that it is
  unavailable instead of failing silently.
- Python 3 for the plugin itself. No third-party Python dependencies.

## Known limitations

Read this before installing, so you know what to expect from your KiCad
setup.

### Which KiCad setups work

The plugin runs `kicad-cli` from `PATH`. For geometry checks it looks for a
Python that can import the KiCad bindings (`pcbnew`): the interpreter named by
`KICAD_PYTHON`, the Python bundled with the KiCad install that provides
`kicad-cli`, then `/usr/bin/python3` and `python3` from `PATH`. Each runs in
isolated mode and writes no script file.

| Your setup | What does not work | What still works |
| --- | --- | --- |
| Linux with the distribution's KiCad 9 package | Nothing known. This is the setup the plugin was built and tested on. | All checks. |
| Nightly or self-built KiCad, or `pcbnew` installed under `~/.local` | Not found by default: isolated mode ignores `PYTHONPATH` and the user site directory. Point at it with `KICAD_PYTHON` or `KICAD_PCBNEW_PATH` (see below). | ERC, DRC with schematic parity and the package audit, as long as `kicad-cli` is on `PATH`. |
| More than one KiCad build installed | The geometry numbers can come from a different build than the DRC run. The plugin reports when the Python bindings and `kicad-cli` are different KiCad versions. | All checks run. |
| macOS or Windows | KiCad normally does not put `kicad-cli` on `PATH`, so the tool is not offered until you add it. Once it is there, the plugin looks for the Python bundled with KiCad and honors `KICAD_PYTHON`. Neither system has been tested by this project. | The skills and the export gate. The other checks should work once `kicad-cli` is on `PATH`, but that is untested. |
| Flatpak KiCad | `kicad-cli` is not on the host `PATH`, so the tool is not offered. Other packaged installs such as Snap are untested. | The skills and the export gate. |

In every case the two skills load and the export gate still runs. It asks
for approval before any fabrication export that has no clean DRC run on
record.

Two environment settings point the plugin at bindings it cannot find by
itself. `KICAD_PYTHON` is an interpreter that can import `pcbnew`, for example
the Python inside a KiCad install the plugin does not find on its own.
`KICAD_PCBNEW_PATH` is a directory that holds `pcbnew.py`; the code in it runs
inside the probe. Both are choices you make, so the plugin does not question
them. The probe itself still runs in isolated mode and writes no script file.

One directory is added without a setting: `lib/python3/dist-packages` next to
the `kicad-cli` that was found. It is offered last on the import path, and only
to the Python that sits next to that `kicad-cli`, so it cannot shadow anything
already installed. It is skipped, as is that Python, when it is not owned by
you or root or can be written by others. On Windows the plugin cannot check
owners, so it only skips programs found through a relative `PATH` entry.

Finding KiCad's own Python on macOS and Windows is tracked in issue #2. That
part is written but has not been tested on either system, so a report from
someone with a Mac or a Windows machine is still needed. The plugin also does
not search the standard install folders: `kicad-cli` has to be on `PATH` first.

### What the checks do not cover

- The tool reports findings; it does not fix them, and it never suppresses
  ERC/DRC rules.
- The export gate observes terminal commands. It cannot see exports performed
  through the KiCad GUI, and it is not a substitute for an independent design
  review.
- The package audit checks consistency and exclusions. It does not prove a
  footprint matches a datasheet, that a plug fits, or that an enclosure works.
  Those are in the skills because they require judgement and measurement.

## Installation

Clone into your Hermes plugins directory and enable:

```bash
git clone https://github.com/DeveshwarH1996/hermes-hardware-design.git \
  ~/.hermes/plugins/hardware-design
hermes plugins validate ~/.hermes/plugins/hardware-design
hermes plugins enable hardware-design
```

Hooks become active immediately; the tool is available in new sessions. No
gateway restart is required by this plugin, and it changes no Hermes settings.

To update later: `git -C ~/.hermes/plugins/hardware-design pull`.

## The `kicad_verify` tool

```
kicad_verify(mode="schematic", path="/path/to/project")
kicad_verify(mode="board",     path="/path/to/project")
kicad_verify(mode="package",   path="/path/to/project/fab",
             exclude_refs=["A1", "U1", "U2"])
```

`path` may be a project directory or the design file itself for the first two
modes; for `package` it is the fabrication directory (or its zip).

### schematic

Runs `kicad-cli sch erc --format json --severity-all` and returns the violation
count, counts by rule type, and the report path.

### board

Runs `kicad-cli pcb drc --format json --severity-all --schematic-parity` and
returns violations, unconnected items and parity issues, plus a pcbnew probe:
footprint/track/via counts (from the PCB API, never from grepping the file), via
sizes, and every zone's net, layers, fill state and filled area.

A clean result is recorded as a **release gate** for that board, keyed to the
file's modification time. Pass `record_gate: false` to check without recording.

### package

Audits a fabrication directory: required documentation, Gerber and drill
presence, BOM/CPL presence, placeholder part numbers (`TBD`, `TBC`,
`PLACEHOLDER`), excluded references in assembly outputs, and whether the zip
matches the directory byte-for-byte.

`exclude_refs` lists owner-installed modules that must not appear in the
assembly BOM or CPL. Board-only `MH*` and `FID*` items are always excluded.
`N/A` is deliberately not treated as a placeholder, because it is legitimate for
owner-supplied parts.

The audit also parses the fabrication outputs themselves:

- **Drill files:** plated and non-plated holes are counted separately, with
  slots, via drill sizes and the smallest hole of each kind. A via drill size on
  the board that has no matching plated drill tool is a problem.
- **Paste layers:** aperture and flash counts per side, and the smallest
  aperture. With the board, the audit looks for paste on the pads of the modules
  you name and on the pads of the connectors you name.
- **Mask layers:** how many vias are exposed, meaning not covered by solder
  mask, on each side, with their positions.

Three lists carry the outcome:

- `problems` are rule violations the audit was asked to enforce: a via drill
  size with no drill tool, no paste on a pad of a connector listed in
  `pin_in_paste_refs` (through-hole pads included), or paste on a pad of a
  module listed in `no_paste_refs`.
- `warnings` are measurements that may also be a deliberate choice: paste
  under a module listed in `exclude_refs`, or an exposed via under a module
  listed in `exclude_refs` or `no_paste_refs`.
- `not_checked` lists every file or check that could not be done, with its
  reason. The result's `complete` field is then `false`. A file the parser does
  not understand lands there. It never counts as a defect.

The position checks need the board the outputs came from and a Python with
`pcbnew`. Pass it with `board=<file>`; without it, a board next to the fab
directory is used. When the board cannot be read, the layers are still measured
and the position checks appear under `not_checked`. KiCad's export convention
negates Y. If fewer than half of the apertures line up with board positions, the
positions are not compared and the result says so.

## The export gate

`pre_tool_call` watches terminal commands for:

```
kicad-cli pcb export gerbers|gerber|drill|pos|ipc2581
```

If the board has no recorded clean DRC+parity pass **after its last
modification**, the call is escalated for human approval with instructions to
re-fill zones and verify first. In a non-interactive session this fails closed,
so an unattended agent cannot export unverified fabrication data.

`post_tool_call` records clean DRC runs automatically, so the normal workflow
of "verify, then export" passes straight through.

Deliberate bypass: set `KICAD_SKIP_RELEASE_GATE=1` when you have verified the
design manually and do not want the gate. It is an escape hatch, not a default.

## The skills

After enabling, load them with:

```
skill_view("hardware-design:hardware-design-process")
skill_view("hardware-design:kicad-release-gates")
```

- **hardware-design-process** — requirements before drawing (exact purchased
  modules, mechanical drawings, connector and antenna constraints, assembly
  split, environment), delegation rules for agents sharing design files,
  independent review, and honest status language.
- **kicad-release-gates** — the physical checks DRC does not perform: port-face
  clearance, antenna keep-outs including copper under the antenna, side/front
  model inspection, pin-to-hole fit, via-to-pad clearance, paste and tenting,
  and the fabrication-package audit.

Plugin skills are read-only and namespaced, so they do not collide with your
own skills.

## Development

```bash
hermes plugins validate .     # manifest, registrations, collisions, security scan
hermes plugins doctor .       # real discovery + register() in an isolated home
python3 tests/smoke_test.py   # hook and package-audit behaviour, no KiCad needed
```

For a live check against a real project, call `kicad_verify` in each mode and
read the measured results rather than trusting the summary.

## Repository layout

```
plugin.yaml                 manifest
__init__.py                 skill/tool/hook registration
tools.py                    verification logic and hooks
skills/                     the two process skills
tests/smoke_test.py         offline behaviour tests
docs/lessons-learned.md     why these gates exist
docs/team-automation.md     proposed event-driven multi-agent kanban workflow
LICENSE                     MIT
```

## License

MIT — see `LICENSE`.
