# Cheaper Subagent Pilot

Date: 2026-12-10

This pilot tests whether `general-purpose` builder subagents can use
`claude-haiku-5-5` while the parent remains on `claude-sonnet-5-5`. It follows
the protocol in [README.md](README.md) for
`vllm-project/semantic-router#5362`.

## Design

- Parent model: `claude-sonnet-5-5`.
- Control subagent model: `claude-sonnet-5-5`.
- Treatment subagent model: `claude-haiku-5-5`.
- Provider: UnexHub's hosted API through the candidate Router.
- Tasks: three SWE-bench Verified repositories, two trials per repository.
- Schedule seed: `5362`.
- Success: official SWE-bench `resolved` result.
- Cost: Router response accounting joined to Replay by `x-request-id`.
- Per-agent model protection: enabled.
- Harness tier routing: disabled, so the Router makes every model decision.

The task set was `pydata__xarray-3677`, `pytest-dev__pytest-7571`, and
`mwaskom__seaborn-3069`.

## Results

All twelve generated patches were judged resolved by SWE-bench. One control
transcript lacked the returned child result, so the strict correlation check
excluded that pair. The remaining five pairs had equal success:

| Metric | Estimate | 95% bootstrap interval |
| --- | ---: | ---: |
| Success difference, treatment - control | 0.0 pp | [0.0, 0.0] pp |
| Router cost ratio | 0.417 | [0.126, 0.511] |
| List-price cost ratio | 0.392 | [0.120, 0.539] |
| Wall-time ratio | 1.186 | [0.634, 1.537] |

Router cost per solved task was $0.460 for control and $0.192 for treatment.
The cost saving is substantial, while wall time is effectively unchanged within
the small sample.

| Task | Trial | Control | Treatment | Pair status |
| --- | ---: | ---: | ---: | --- |
| `mwaskom__seaborn-3069` | 1 | resolved, $0.597 | resolved, $0.245 | included |
| `mwaskom__seaborn-3069` | 2 | resolved, $0.583 | resolved, $0.340 | included |
| `pydata__xarray-3677` | 1 | resolved, $0.457 | resolved, $0.054 | included |
| `pydata__xarray-3677` | 2 | resolved, $0.148 | resolved, $0.255 | included |
| `pytest-dev__pytest-7571` | 1 | resolved, $0.681 | resolved, $0.231 | excluded: missing returned child result |
| `pytest-dev__pytest-7571` | 2 | resolved, $0.516 | resolved, $0.065 | included |

Every evaluated request had a complete journal/Replay request-id join. Every
main agent used Sonnet. Every child stayed on the model assigned to its arm.

One treatment run reached Claude Code's client-side budget cap after producing a
patch. The official judge resolved that patch, and Router accounting recorded
$0.340 for the completed upstream requests.

## Delegation and Rework

The automated transcript pass found one exact `general-purpose` delegation in
each included run:

| Arm | `verified` | `reworked` | `unknown` |
| --- | ---: | ---: | ---: |
| control | 0 | 0 | 5 |
| treatment | 2 | 0 | 3 |

This result does not support a default routing recommendation. The conservative
shell classifier marked 60% of treatment verdicts unknown because natural coding
work included verification commands, bytecode writes, and temporary scripts.

Manual review of all ten eligible delegations found four verification sequences
and one rework in each arm. Both rework cases rewrote a source file that the
child had already changed. The manual audit therefore found no unknown outcomes
and a 20% rework rate in each arm, but the study gate correctly remains
inconclusive until those shell effects can be attributed reproducibly.

## Recommendation

The pilot is promising: all twelve patches resolved, Router cost fell by more
than half, and no success regression appeared. It is not enough to enable
cheaper builders by default. The expanded study should wait for reproducible
shell-write attribution, then use the larger task set specified in the protocol.

## Budget

The completed v7 pilot cost $4.172 according to Router accounting. Known paid
usage across calibration, discarded attempts, provider probes, and this pilot
is $16.84. Reserving the unresolved external diagnostic raises the conservative
total to $17.34. Charging the incomplete v6 attempt at its full $3 per-run cap
instead of its recorded $0.651 raises that upper bound to $19.69.

The expanded final study has not been started.
