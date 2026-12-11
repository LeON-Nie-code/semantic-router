# Sonnet and Haiku as delegated coding agents

With Sonnet 5.5 as the parent, switching the builder to Haiku 5.5 reduced
estimated cost by 59% across 24 paired trials. The Sonnet-builder arm had 21
successful runs and the Haiku-builder arm had 19. Keep the current routing
default while the self-hosted comparison in [#5362][issue] remains open.

## Method

- Eight SWE-bench Verified tasks from distinct repositories, with three
  trials per task and two arms per trial. The [per-run results][results] list
  the dataset revision and repository base commits. Arm order was randomized
  within each pair with seed 5362.
- Both arms used hosted Sonnet 5.5 for the parent, the same task and tool set
  within a pair, and Claude Code 2.1.341. The Router assigned the
  `general-purpose` builder either Sonnet 5.5 or Haiku 5.5 and pinned each
  agent to its assigned model.
- The final cohort retains 13 unaffected pairs and replaces 11 pairs affected
  by the original test environment or a budget stop. The replacement pairs
  used pinned task images, the benchmark's Conda environment, and an offline
  check of the public tests before execution. The original $3 Claude Code cap
  never stopped a retained run. The replacement runs omitted that cap.
- SWE-bench 5.0.2 scored the final code from each run. One Xarray attempt with
  an upstream stream failure was retried and is outside the 48 scored runs.
- Each included run has one builder with an exact parent-child transcript
  match, a successful edit, and model evidence in the matched Router and
  client records. Costs use configured Router rates. Seven requests without
  a Replay cost were priced from matching client usage. Provider charges are
  separate from these estimates.

## Results

| Metric | Sonnet builder | Haiku builder |
| --- | ---: | ---: |
| Resolved | 21/24 | 19/24 |
| Total Router estimate | $11.093 | $4.563 |
| Router estimate per resolved run, including failed runs in the cost | $0.528 | $0.240 |
| Total wall time | 82.2 min | 97.0 min |
| Parent reworked a builder-edited file | 5/24 | 4/24 |

Both arms passed in 18 pairs and failed in two. Sonnet alone passed in three
pairs and Haiku alone passed in one. Haiku cost less in 22 pairs and finished
faster in seven.

| SWE-bench instance | Sonnet resolved | Haiku resolved |
| --- | ---: | ---: |
| `django__django-10554` | 2/3 | 0/3 |
| `matplotlib__matplotlib-25775` | 3/3 | 3/3 |
| `pallets__flask-5014` | 3/3 | 3/3 |
| `pydata__xarray-4695` | 3/3 | 3/3 |
| `pylint-dev__pylint-7080` | 1/3 | 1/3 |
| `pytest-dev__pytest-7432` | 3/3 | 3/3 |
| `sphinx-doc__sphinx-8593` | 3/3 | 3/3 |
| `sympy__sympy-15349` | 3/3 | 3/3 |

### Cost and time

Replay and the client journal account for 1,159 completed inference requests.
Builder calls accounted for 78% of the estimated savings. Haiku made 417
builder calls to Sonnet's 300, with 2.47 times the cumulative input tokens.
Builder cost fell from $5.782 to $0.694 at the configured rates. Parent cost
fell from $5.311 to $3.868. On Pylint, extra parent cost outweighed the builder
savings, and the Haiku arm cost more overall.

Time between delegation and return rose from 44.4 to 67.9 minutes across
the 24 runs per arm. Time from return to the parent's final answer fell from
29.9 to 20.3 minutes. These are elapsed times across tool calls, model calls,
and any overlapping parent activity.

### Parent rework and task outcomes

A parent action counts as rework when it changes a file the builder
successfully edited, including a test or changelog. Inspecting or testing the
edit counts as verification. The Sonnet arm had 19 verified and five reworked
returns. The Haiku arm had 19 verified, four reworked, and one kept return.
All nine runs with rework ultimately passed.

Django accounts for the two-run net score difference. In the two Django trials
that only the Sonnet arm resolved, its parent edited source files after the
builder returned and spent 327 and 145 seconds on post-return work. The Haiku
arm spent 50 and 24 seconds on that phase and failed the final judge in both
trials. The judge scores the final code, so these traces show how the parent
contributed to the outcome. They cannot isolate the builder's standalone score.

The eight-task sample supports reporting observed savings and failure cases.
It leaves open how broadly those savings hold and how a self-hosted builder
would compare.

[issue]: https://github.com/vllm-project/semantic-router/issues/5362
[results]: agentic-comparison.json
