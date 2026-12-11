# Transcript Rework Calibration

The study uses Claude Code transcripts to identify each delegated child, then
reviews the parent's actions after the child returns.

## Parent and child records

The parent tool call and its result share a tool-use ID. The result's agent ID
identifies the child transcript. The analyzer checks the session, the delegated
prompt, and the returned final text before accepting the match. The review
window ends at the next human prompt.

In the initial transcript sample, one `Explore` call matched its child record.
Fifteen other child files belonged to sidechains with no matching `Agent` call.
The parent accepted the `Explore` result without a follow-up edit or check.

## Builder calibration

Claude Code 2.1.92 ran small Python and Go tasks using hosted Haiku on
December 10, 2026. Twelve `general-purpose` builders performed successful file
edits. The manual review agreed with the analyzer on all twelve outcomes.

| Check | Result |
| --- | ---: |
| Exact parent and child matches | 12/12 |
| Confirmed child edits | 12/12 |
| Kept without verification | 8 |
| Verified by the parent | 4 |
| Incorrectly marked `kept` | 0 |

Completed-task usage was estimated at $4.773. The paired coding study uses a
separate task set.

## Shell commands

The analyzer recognizes read-only shell commands. A shell command can also run
checks that write bytecode, write temporary files, or edit source files. When
its effects are ambiguous, the analyzer emits `unknown` for manual review.

The [pilot](pilot.md) contained twelve eligible delegations. Nine automated
verdicts were `unknown`. Reviewing the command and its result distinguished
verification from edits to child-owned files. Both the pilot and main study
report the manual verdicts alongside the automated output.
