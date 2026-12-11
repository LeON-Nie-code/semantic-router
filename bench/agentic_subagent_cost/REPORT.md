# Delegated Coding Subagent Study

Both arms used Claude Sonnet 5.5 for the parent. The control kept Sonnet for the general-purpose builder, and the treatment used Claude Haiku 5.5. Both models were hosted on the same provider.

## Method

- SWE-bench Verified test revision `78f471bf655a3137b2e8a75af1501690ec009ec3`.
- Eight tasks from distinct repositories, disjoint from the pilot, with three paired trials per task.
- Randomized arm order within each pair using seed 5362.
- Each prompt asked the parent to delegate all repository edits to one general-purpose builder.
- Both arms used the same task prompt, tool set, 60-turn limit, and `--max-budget-usd 3`. The CLI applies this limit to its own cost estimate for one run, including subagent calls.
- Claude Code 2.1.341 in the same network-isolated container for both arms. Requests reached the Router through the local gateway. The Router owned the provider credential.
- The official SWE-bench harness 5.0.2 judged code submitted at the task's pinned base revision.
- Journal and Replay must match by request and session. A qualifying builder must have its own model evidence, an exact parent-child transcript match, and a successful repository edit.
- Transport failures were recorded separately. Affected runs were retried with the same inputs. A completed run that failed SWE-bench kept that result.

## Results

The study scored 48 of 48 planned runs. SWE-bench evaluated 47 code submissions. One run produced no code submission and counts as unresolved. Sonnet resolved 21/24 (87.5%) and Haiku resolved 18/24 (75.0%).
The model and delegation evidence qualified 21 of 24 planned pairs. In those pairs, Sonnet resolved 18/21 (85.7%) and Haiku resolved 17/21 (81.0%).

The cost comparison uses 20 pairs with complete token and cost records.

| Task | Control resolved | Treatment resolved |
| --- | ---: | ---: |
| `pytest-dev__pytest-7432` | 3/3 | 3/3 |
| `sphinx-doc__sphinx-8593` | 3/3 | 3/3 |
| `pydata__xarray-4695` | 3/3 | 3/3 |
| `pylint-dev__pylint-7080` | 1/3 | 1/3 |
| `matplotlib__matplotlib-25775` | 3/3 | 2/3 |
| `pallets__flask-5014` | 3/3 | 3/3 |
| `sympy__sympy-15349` | 3/3 | 3/3 |
| `django__django-10554` | 2/3 | 0/3 |

| Paired metric | Estimate | 95% task bootstrap interval |
| --- | ---: | ---: |
| Router cost estimate ratio | 0.508 | [0.324, 0.765] |
| Token-rate estimate ratio | 0.507 | [0.330, 0.741] |
| Wall time ratio across scored pairs | 1.094 | [0.900, 1.338] |

Router estimates totaled $6.183 for control and $3.144 for treatment. The corresponding Claude Code estimates were $12.367 and $13.747. The token-rate comparison uses $2/$10 per million input/output tokens for Sonnet and $0.10/$0.50 for Haiku. The provider invoice is separate from these estimates.
The study recorded 1,005 completed inference requests, including 797 in the scored pairs. All 411 parent requests selected Sonnet. Replay shows Sonnet for all 285 completed control builder requests and Haiku for all 309 completed treatment builder requests.
The Claude Code cap ended 2 control and 3 treatment runs. Submissions were evaluated using the code available when the run ended.
Transport failures required 0 control and 3 treatment retries.

Across the 20 complete-cost pairs, the Router estimated $3.148 for control parent requests and $2.941 for treatment parent requests. The corresponding builder estimates were $3.036 and $0.203. Builder requests accounted for 93% of the estimated savings even though the Haiku builders made more requests (198 vs. 184).

The three-run gap in the full task scores came from Django (two runs) and Matplotlib (one run). The Haiku builder did not return before the cap in two of those runs. In Django trial 3, both builders returned. The parent in the Sonnet-builder run edited two files the builder had changed, and the submission passed. The parent in the Haiku-builder run verified its builder's changes, and the submission failed.

## Parent Rework

Each arm launched 24 `general-purpose` builders. There were 23 reviewable returns with Sonnet and 22 with Haiku. The subset where both arms returned a qualifying result contains 21 pairs.

A parent action counts as rework when it changes a file that the child successfully edited. Review and test commands count as verification. Changes limited to files the child did not edit are outside this metric.

| Arm | Runs | Verified | Reworked | Stopped before child returned | Rework among returns |
| --- | ---: | ---: | ---: | ---: | ---: |
| Sonnet builders | 24 | 21 | 2 | 1 | 2/23 (8.7%) |
| Haiku builders | 24 | 18 | 4 | 2 | 4/22 (18.2%) |

In the 21 matched pairs, rework was 1/21 (4.8%) with Sonnet and 3/21 (14.3%) with Haiku. All six runs with rework passed the judge. One Haiku-group intervention corrected a changelog filename. The other five changed source files.

The three runs that ended before a child returned retain their task scores. They have no post-return parent verdict.

| Task | Trial | Builder | Task outcome |
| --- | ---: | --- | --- |
| `matplotlib__matplotlib-25775` | 1 | Sonnet | Resolved from the code on disk |
| `matplotlib__matplotlib-25775` | 3 | Haiku | Unresolved |
| `django__django-10554` | 2 | Haiku | Unresolved, no code submission |

## Interpretation

The cheaper builders cut the estimated cost, with fewer successful runs overall and more parent rework among reviewable returns. Keep the default routing policy.

The Router’s configured prices determine its estimates. Both arms used hosted models. Evaluating a self-hosted builder would require measuring its serving cost and task outcomes.
