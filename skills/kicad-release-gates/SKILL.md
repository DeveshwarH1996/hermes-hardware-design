---
name: kicad-release-gates
description: Use before exporting KiCad fabrication data or declaring a PCB ready. Physical verification checklist and the DRC/parity release gate.
---

# KiCad release gates

Run these before any fabrication export and before calling a board done. Use the `kicad_verify` tool where it covers the check; do the physical checks explicitly, because DRC alone does not catch them.

## Electrical gate

- `kicad-cli sch erc --format json --severity-all` → zero violations.
- `kicad-cli pcb drc --format json --severity-all --schematic-parity` → zero violations, zero unconnected items, zero parity issues.
- Re-fill zones before plotting and re-run DRC after any edit.
- No rule suppressions or exclusions. Fix the cause.

## Physical checks DRC will not do for you

- Connectors: measure the port face against the board edge and confirm the plug body can enter. Not a courtyard proxy.
- Antennas: confirm the carrier and copper follow the module datasheet's keep-out, including copper UNDER the antenna, not just beyond the module.
- 3D models: inspect side and front orthographic views. Only pins may cross the carrier. Top and isometric views hide Z errors.
- Hole-to-pin fit: compute pin diagonal plus plating tolerance for real headers and sockets, not just the module's own holes.
- Reflow joints: keep via holes off pads that will be reflowed; measure hole-to-pad distance to avoid solder wicking.
- Signals: check clearance to pads on OTHER nets, especially low-voltage logic near higher-voltage power pads.
- Paste: no apertures on hand-soldered modules; required apertures present for pin-in-paste connectors.
- Vias: tenting as intended, and no exposed copper under modules with back-side parts.
- Counts come from the PCB API, never from grepping the file (keep-out text contains the word "vias").

## Package gate

`kicad_verify(mode='package', path=<fab dir>, exclude_refs=[...], pin_in_paste_refs=[...], no_paste_refs=[...])` plus manual review:

Read the result in this order. `problems` lists broken rules. `warnings` lists
measurements that may also be a deliberate choice, such as paste under an
excluded module. `complete` is `false` when a file or check could not be done;
`layers.not_checked` says which and why. `pass: true` with `complete: false`
means no rule was broken among the checks that could run. It does not mean
the package was fully checked, so say what was left out.

- Closed outline with any notches present in the exported Edge.Cuts.
- Plated and non-plated drills separated; slots identified as plated. The audit
  counts them from the drill files and compares via drill sizes with the tools
  in them when it has the board.
- Assembly BOM and CPL contain only parts the assembler places: no owner-installed modules, mounting holes, or fiducials. Full BOM keeps them marked do-not-place.
- No placeholder MPNs; distributor fields match the schematic.
- Coordinate frame stated consistently across README, drawings and CPL.
- Zip matches the directory byte-for-byte; old revisions removed.
- Assembly instructions verified against actual pin voltages and orientations — prose errors cost modules.

## Export hook

This plugin's `pre_tool_call` hook escalates `kicad-cli pcb export gerbers|drill|pos|ipc2581` for human approval unless a clean DRC+parity pass was recorded after the board's last modification. `KICAD_SKIP_RELEASE_GATE=1` bypasses it deliberately; use that only when you have verified manually.
