---
name: hardware-design-process
description: Use when running a multi-agent electronics or hardware design. Requirements-first workflow, delegation rules, and independent review discipline learned from real board builds.
---

# Multi-agent hardware design process

The value of a team is separation of duties, not parallelism. Most design files cannot be edited by two agents at once, so the pipeline is: implement → verify the artifact → independent review → commit. Whoever built something is never the only one checking it.

## 1. Requirements before any drawing

Settle these first and write them down. Most expensive rework comes from skipping them.

- The EXACT purchased modules: distributor order evidence and the vendor's mechanical drawing, not a generic part with a similar name.
- Pin order, pitch, body dimensions, and which way the sensing face or grille points.
- Connectors: where the port face is relative to the module edge, and what clearance the plug's moulded body needs.
- Antenna guidance from the module datasheet: keep-outs, board-edge or cutout expectations, nearby metal.
- What the assembler populates versus what the owner hand-installs.
- The environment: humidity, condensation, enclosure material, venting, cleaning and coating.

Write the acceptance validators from these physical requirements, not from geometric proxies. A courtyard-overlap check does not prove a plug can seat; a top render does not prove a model is not below the board; a hole that matches the module does not prove a standard header pin fits.

## 2. Delegation rules

- One worker owns a file at a time. Parallel work is for research, sourcing, and staging artifacts; attachment to shared design files is serialized.
- Briefs are contracts: scope, exact constraints, required validation, commit message, and what NOT to change.
- Slice tasks small enough to finish with a commit. If a worker stops mid-task, resume it with a finish-only brief rather than restarting the work.
- Verify the artifact, never the self-report. Read the actual diff, re-run the checks yourself, and look at the renders.
- Commit after each verified step so a wrong direction can be reverted cheaply.

## 3. Independent review

- A different model reviews each gate read-only, with measured findings instead of opinions.
- Every finding is either fixed or explicitly justified in writing. No suppressed ERC/DRC rules, ever.
- Bring the reviewer in early (schematic, then placement) rather than only at the end.

## 4. Status language

Say "my checks pass" until independent review has actually approved. Do not call a design verified, complete, or ready on the strength of your own checks. Report what is unverified as plainly as what passed.

## 5. Owner checkpoints

Ask the owner before: changing board outline or mounting, altering the assembly split, adding scope, spending money, or pushing/merging. Their knowledge of the physical parts outranks the team's inference.
