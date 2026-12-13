# Lessons learned

Why this plugin exists, in concrete terms. These are the defects that survived
an implementer's own checks and were caught later by independent review or by
auditing the actual artifacts instead of the agent's report.

## Physical requirements beat geometric proxies

- A placement validator reported USB access as "pass" because it measured
  courtyard overlap. The port face was actually 1.2 mm behind the board edge and
  a cable might not have seated. Validators must measure the property that
  matters: the port face, not a proxy.
- A 3D model looked fine in top and isometric renders while its back-side parts
  extended below the carrier board. Side and front orthographic views exposed it
  immediately. Always inspect the Z axis.
- A footprint's holes matched the module perfectly and still could not accept a
  standard 1.27 mm header: 0.4 mm square pins have a 0.57 mm diagonal, and
  plating tolerance eats the margin. Compute pin fit, not just module fit.
- A first antenna notch removed board material beyond the module but left the
  carrier directly under the antenna. The datasheet's keep-out drawing, not
  intuition, defines the required cutout.

## Clearances are about other nets and about assembly

- A signal trace passed 0.21 mm from a 5 V pad. Nothing in DRC flagged the
  system-level consequence: 5 V on a 3.3 V-only pin.
- Ground vias overlapped reflow pads. Electrically fine; in production they wick
  solder out of the joint. Measure hole-to-pad distance.

## Process

- Independent review caught all of the above after self-checks passed. Keep the
  reviewer independent and give them authority to reject.
- A via count of 56 was really 40 because a text grep matched keep-out
  definitions. Count objects through the PCB API.
- Assembly prose was a defect source: wrong supply voltage in the notes, wrong
  pad corner, an impossible socket recommendation, and a coordinate frame that
  disagreed with the Gerbers. Technical text needs verification too.
- Agents stopped before committing more than once. Small tasks with early
  commits are cheaper to resume than large ones.
- "My checks pass" and "independently reviewed" are different claims. Confusing
  them in status reports misleads the owner.

The tool automates the mechanical parts of this. The skills carry the judgement.
