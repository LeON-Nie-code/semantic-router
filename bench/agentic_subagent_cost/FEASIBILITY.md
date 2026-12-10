# Transcript Rework Feasibility Findings

Date: 2026-12-09

This document records the transcript-correlation and rework classification
feasibility findings established during the initial probe.

## Scope and Local Sample

The probe inspected the local Claude Code transcript store read-only. No model
call, GitHub write, issue comment, or repository push was made.

Local sample evaluated:

- 1 parent transcript;
- 16 files under `subagents/`;
- 1 real parent `Agent` tool call;
- 15 automatic sidechains, including compaction and aside-question runs, which
  had no corresponding parent `Agent` call and were excluded.

The single real delegated agent was type `Explore`, not `general-purpose`.

## Verified Exact Join

The single real delegation correlated exactly:

| Check | Result |
| --- | --- |
| Spawn `tool_use_id` equals tool-result id | pass |
| `toolUseResult.agentId` resolves to one child file | pass |
| Parent and child `sessionId` match | pass |
| Spawn prompt equals returned prompt | pass |
| Spawn prompt equals first child user message | pass |
| Child final answer hash equals returned content hash | pass |

The child transcript contained 167 records and 74 tool calls. The association
is direct; time-window matching and fuzzy text lookup are unnecessary.

## Rework Classification Result

Between the child result and the next human prompt, the parent produced a final
answer and performed no file reads, writes, or edits. The verdict is `kept`.

The next human prompt changed the requested deliverable. That later work is
outside the parent window and is not counted as rework of the delegated task.

## What Was Proven

- Claude Code currently records enough stable identifiers to join the tested
  parent and child transcripts.
- Automatic sidechains must not be treated as delegated subagents; the
  `toolUseResult.agentId` join filters them correctly.
- A deterministic first-pass rework classifier is feasible without model calls
  or paid API usage.
- Human follow-up must be a hard boundary, or ordinary follow-up work will be
  mislabeled as rework.

## Real Builder Calibration

A paid calibration run on 2026-12-10 exercised 12 real `general-purpose`
builder delegations across Python and Go changes:

| Check | Result |
| --- | --- |
| Exact parent/child joins | 12/12 |
| Child write-tool evidence | 12/12 |
| Manual analyzer agreement | 12/12 |
| Verdicts | 8 `kept`, 4 `verified` |
| `unknown` rate | 0% |
| False `kept` labels after manual audit | 0 |

The calibration reported $4.773 in completed-task usage, with a conservative
$5.273 upper bound. This satisfies the builder and human-audit gate for the
pilot; it does not replace the task-level analysis of rework prevalence.

## Unproven Cases and Limitations

The initial local probe left four cases open. Real-builder calibration now
covers the first two; the shell and historical-schema limits remain:

1. **Bash-Only Rework**: The probe detects file modifications via file read/write
   tools. It does not attribute rework performed entirely through shell commands or
   untracked script invocations.
2. **Older Transcript Versions**: The probe only covers the current Claude Code
   transcript schema and does not guarantee compatibility with older transcript
   formats.

The analyzer now handles CRLF/HTML transport normalization and separates
conservative read-only verification commands from shell commands that can
mutate files. Mutation remains `unknown` when the transcript cannot attribute
the affected files.

## Pilot Follow-up

The paid three-task pilot exposed a larger gap than the calibration fixtures.
Eight of ten eligible builder delegations contained parent `Bash` activity that
the conservative analyzer could not classify from tool metadata alone, so the
automated `unknown` rate was too high for a routing recommendation.

Manual review of those ten transcripts found four verification sequences and
one rework in each arm. Both rework cases rewrote a source file already changed
by the child. The reviewer reached zero manual `unknown` outcomes, but that does
not replace a reproducible analyzer result. The pilot therefore remains
inconclusive at the protocol gate.

Before the expanded study, shell-effect attribution needs a separate command
parser that records repository writes, scratch-only writes, and verification
commands without treating every `Bash` call as ambiguous.
