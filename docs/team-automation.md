# Team automation design — event-driven kanban for hardware projects

Status: design proposal, not yet implemented. Contributions welcome.

Three agent roles per project, coordinated by board state instead of chat:

| Role | May edit designs | Approves work |
| --- | --- | --- |
| project-owner | no | moves cards to Done after sign-off |
| circuit-design-engineer | yes, for cards it owns | never its own work |
| circuit-verification-engineer | no | signs off or files findings |

The verifier should run on a different model from the designer so their blind
spots do not match.

## Event → action rules

| Board event | Automatic action |
| --- | --- |
| Card created or moved to Ready | Assign the design engineer. It claims the card only if no active card holds the same files. |
| Card moved to In progress | Record the file ownership lock and the required evidence. |
| Card moved to Review | Unassign the designer; assign and launch the verification engineer with the card's evidence, diff and validation output. |
| Review finds defects | Move the card back to In progress with findings attached and reassign the designer. Linked fix cards are preferred over reopening the same card repeatedly. |
| Verifier signs off | Only the project-owner role may move the card to Done, and only with the required artifacts present. |
| Card blocked | Notify the project owner. If the blocker needs an owner decision, money, a merge, or a board-outline change, escalate to the human and wait. |
| Card done | Archive the evidence with the card and report to the human. |

## Rules that keep this safe

- File ownership is the lock. Cards touching the same file are serialized;
  parallel work is for research, sourcing and staging artifacts.
- Assignment and transitions must be idempotent: a repeated event must not
  spawn a second agent run.
- Done requires artifacts — DRC/ERC output, measured checks, renders, and the
  review verdict — not an agent's summary.
- Every transition is logged with actor, timestamp and evidence links.
- A human approval card type gates spending, merging, pushing and scope changes.

## Implementation notes for Hermes

- Use one kanban board per hardware project and one profile per role, with the
  plugin's skills loaded in each profile.
- Hermes already exposes kanban hooks such as `kanban_task_claimed`,
  `kanban_task_completed` and `kanban_task_blocked`. The exact transition events
  (created, moved-to-Review) must be confirmed against the installed Hermes
  version before implementation; if a transition hook is missing, request the
  seam upstream rather than patching Hermes, and keep any interim state watcher
  strictly idempotent.
- The existing `pre_tool_call` fabrication gate stays in force regardless of
  board state: no export without a fresh DRC+parity pass.

## Open questions

- How review evidence is attached to a card so the verifier gets the same
  artifacts the designer produced.
- How to express file ownership so overlapping cards are detected reliably.
- Whether sign-off is a card field, a comment from the verifier profile, or a
  separate approval card.
- How the human's WhatsApp/CLI replies map onto approval cards.
