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

All twelve runs resolved their SWE-bench tasks. All six pairs qualified after
the transcript analyzer recognized queued subagent completion notices.

| Metric | Estimate | 95% bootstrap interval |
| --- | ---: | ---: |
| Success difference, treatment - control | 0.0 pp | — |
| Router estimate ratio | 0.399 | [0.247, 0.511] |
| List-price cost ratio | 0.386 | [0.253, 0.539] |
| Wall-time ratio | 1.200 | [0.937, 1.537] |

The Router estimated $4.172 in total, or $0.497 per resolved task for control
and $0.198 for treatment. Claude Code estimated $7.737 for control and $9.129
for treatment using its own rate schedule. The sample was small and every run
passed, so the observed success difference was zero.

| Task | Trial | Control | Treatment | Pair status |
| --- | ---: | ---: | ---: | --- |
| `mwaskom__seaborn-3069` | 1 | resolved, $0.597 | resolved, $0.245 | included |
| `mwaskom__seaborn-3069` | 2 | resolved, $0.583 | resolved, $0.340 | included |
| `pydata__xarray-3677` | 1 | resolved, $0.457 | resolved, $0.054 | included |
| `pydata__xarray-3677` | 2 | resolved, $0.148 | resolved, $0.255 | included |
| `pytest-dev__pytest-7571` | 1 | resolved, $0.681 | resolved, $0.231 | included |
| `pytest-dev__pytest-7571` | 2 | resolved, $0.516 | resolved, $0.065 | included |

Every evaluated request had a complete journal/Replay request-id join. Every
main agent used Sonnet. Every child stayed on the model assigned to its arm.

One treatment run reached Claude Code's client-side budget cap after producing a
patch. The official judge resolved that patch, and Router accounting recorded
$0.340 for the completed upstream requests.

## Delegation and Rework

The automated transcript pass found one exact `general-purpose` delegation in
each included run:

| Arm | `kept` | `verified` | `reworked` | `unknown` |
| --- | ---: | ---: | ---: | ---: |
| control | 1 | 0 | 0 | 5 |
| treatment | 0 | 2 | 0 | 4 |

The classifier marked four treatment verdicts and five control verdicts unknown
because the shell activity included both verification and writes. During manual
review, a parent edit to a file the child changed counted as rework, including
changes to tests. Control had one accepted result, two verified results, and
three reworks, one of which only corrected an issue reference. Treatment had
five verified results and one rework.

## Recommendation

Both arms resolved all three tasks in both trials. The Router estimate goes
down under the configured rates. The expanded study uses a disjoint task set
and reviews the effects of shell commands on the child’s changes.
