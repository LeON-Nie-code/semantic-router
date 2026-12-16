# Switching a coding agent's model after compaction

Can a coding agent hand off a fix to a cheaper model when it compresses
its history? On 24 SWE-bench Verified tasks, Qwen Plus and a switch to
Flash after automatic compaction solved **the same 12 tasks**. Switching
saved 10.5% of the full task cost. The success interval still allows a
loss of 16.7 percentage points. For [#5540](https://github.com/vllm-project/semantic-router/issues/5540)
we recommend keeping the current model by default.

## Paired results

Each pair starts from one investigation and one summary. One branch
stays on the original model and the other switches for implementation.
The four rows reuse the same 24 tasks. Investigations were independent
across rows, so differences between rows cannot isolate the effect of
how compaction was triggered.

| Trigger | Direction | Solved, stay → switch | Both / stay only / switch only / neither | Change in success, pp (95% interval) |
| --- | --- | ---: | --- | --- |
| Manual | Plus → Flash | 13 → 14 | 13 / 0 / 1 / 10 | +4.2 [−16.6, +23.8] |
| Manual | Flash → Plus | 11 → 12 | 11 / 0 / 1 / 12 | +4.2 [−16.6, +23.8] |
| Auto | Plus → Flash | 12 → 12 | 12 / 0 / 0 / 12 | 0.0 [−16.7, +16.7] |
| Auto | Flash → Plus | 13 → 12 | 12 / 1 / 0 / 11 | −4.2 [−23.8, +16.6] |

Three pairs disagreed. After manual compaction, only the switched model
solved `sympy__sympy-15345` (Flash) and `pydata__xarray-3305` (Plus).
After automatic compaction, Flash solved `matplotlib__matplotlib-25311`
and the switch to Plus did not.

### What switching saves

Costs are CNY at list prices for measured usage. The change is switch
minus stay. Cost per solve includes spending on unsuccessful tasks.

| Trigger | Direction | Mean per task, stay → switch | Change in mean (95% interval) | Cost per solve, stay → switch |
| --- | --- | --- | --- | --- |
| Manual | Plus → Flash | 0.3180 → 0.2847 | −0.0332 [−0.0399, −0.0273] | 0.587 → 0.488 |
| Manual | Flash → Plus | 0.0501 → 0.0848 | +0.0347 [+0.0291, +0.0409] | 0.109 → 0.170 |
| Auto | Plus → Flash | 0.3405 → 0.3047 | −0.0358 [−0.0525, −0.0256] | 0.681 → 0.609 |
| Auto | Flash → Plus | 0.0448 → 0.0808 | +0.0360 [+0.0265, +0.0499] | 0.083 → 0.162 |

By the first automatic handoff, Plus had already spent ¥0.2968 per task
on average. The remaining work cost ¥0.0437 on Plus and ¥0.0079 after
switching to Flash. Most of the bill was already fixed at the switch point.

### Automatic compaction on real tasks

For the main experiment we set the Claude Code window to 100,000 tokens
and the automatic trigger to 15% when resuming the investigation. The
client consumed the provider's real usage counts and generated the
summary without a slash command. Median input fell from 31,008 tokens on
the first summary request to 5,622 on the next main request. All 96
first continuations carried the automatic compaction hint. In the manual
group, resuming after `/compact` lost the hint in all 96 continuations.
The client hook provided the boundary for both groups.

One task, `django__django-11138`, triggered eight further compactions
across its four automatic branches. The summary requests kept their own
binding to the origin. The subsequent main requests stayed on the assigned
backend. In the Plus stay branch, Claude Code stopped after the context
repeatedly filled up. We graded its partial patch. All four branches
failed. Excluding this task changes the Plus → Flash saving from 10.5%
to 8.9% and leaves the solve counts unchanged.

### Long-context check

We also kept the 100,000-token window and removed the percentage override.
This exercises Claude Code's normal trigger percentage in a configured
window. We supplied real source files in batches during a tool-free
investigation. Across 12 checkpoints, the first summary request had
98,251–121,570 input tokens (median 101,000). The first implementation
request had 3,389–4,230 (median 3,910). All 24 branches carried the
automatic hint and none read cached tokens on that first request.

This check reused one task per repository. We started with xarray-3095
and Django 11138, then included the first ID from each remaining repository.
It tests handoff under longer prompts. It adds no independent tasks to the
primary comparison.

| Direction | Solved, stay → switch | Success change, pp (95% interval) | Mean cost, stay → switch | Cost change (95% interval) |
| --- | --- | --- | --- | --- |
| Plus → Flash | 3/6 → 3/6 | 0.0 [−51.8, +51.8] | 0.7187 → 0.6415 | −0.0772 [−0.1207, −0.0385] |
| Flash → Plus | 1/6 → 2/6 | +16.7 [−51.6, +69.1] | 0.2016 → 0.2782 | +0.0765 [+0.0484, +0.1063] |

### Short-history pilot and turn limit

An earlier pilot ran ten different tasks without the source index and
used manual compaction. Plus → Flash solved 5/10 versus 6/10 and saved
41%. Only 54% of the Plus stay cost had accrued by the handoff, compared
with 88% in the larger manual group. Workloads and task sets also differ.

We resumed the 18 capped pilot branches for up to 14 extra turns each
and graded the resulting patches. Plus → Flash remained at 6 → 5 solves.
Flash → Plus went from 5 → 4 to 5 → 6 solves. The offline report gives
intervals for both limits. The main experiment uses the original 14 turns
for every branch.

## What can the Router detect in time?

[Claude Code gateway hints](https://code.claude.com/docs/en/llm-gateway-protocol#gateway-hint-headers)
distinguish the summary request from the next main request.
`probe.py` runs Claude Code 2.1.341 against a loopback Messages stub. It
labels the first main request after the client's `PostCompact` hook and
excludes the summary itself. The three rules use only current and earlier
requests on the same session key.

- **Hint** checks `x-claude-code-context-compacted` for `manual`, `auto` or
  `reactive`. The test covers manual and automatic compaction.
- **Prefix** checks whether the previous main message list is still a prefix.
  It drops cache annotations and treats a string and a single text block
  as equivalent. The first request on a new key has no comparison.
- **Size** checks for a drop of at least half in the byte length of
  those normalized messages, serialized as compact UTF-8 JSON. This
  approximation works before the provider returns a token count.

Ten sessions per scenario gave the following counts. The stub reports high
input usage to trigger automatic compaction. Rewind restores an earlier
client snapshot. Edit replaces the history under the same session ID.

Each rule column shows misses / false alarms.

| Scenario | Compactions | Other comparisons | Hint | Prefix | Size |
| --- | ---: | ---: | ---: | ---: | ---: |
| Manual, live process | 10 | 20 | 0 / 0 | 0 / 0 | 0 / 0 |
| Automatic, live process | 10 | 60 | 0 / 0 | 0 / 0 | 0 / 0 |
| Manual, process restored between turns | 10 | 20 | 10 / 0 | 0 / 0 | 0 / 0 |
| Manual, hints disabled | 10 | 20 | 10 / 0 | 0 / 0 | 0 / 0 |
| Rewind | 0 | 30 | 0 / 0 | 0 / 10 | 0 / 0 |
| Edited history | 0 | 30 | 0 / 0 | 0 / 10 | 0 / 10 |
| Clear | 0 | 20 | 0 / 0 | 0 / 0 | 0 / 0 |

The hint missed 20/40 events overall and 0/20 in a live process with hints
enabled. It fired on 0/200 other comparisons. Prefix breaks caught all 40
events but fired on 20/200 other comparisons, including every deliberate
rewind and edit. Size also caught all 40 and fired on 10/200 others. The
stub always returns a short summary, making large drops easy to detect.
The scenario mix is controlled, so these rates describe this probe.

All ten `/clear` calls changed session ID. In four additional live provider
checks covering both origins and destinations, the Router established a new
baseline each time. A fresh key alone cannot tell whether the user resumed
the old task. We exclude clears from the task-success comparison.

## How often is there an opportunity?

We reran the hash analysis from [#5371](https://github.com/vllm-project/semantic-router/pull/5371)
and [1krsandeep's #5588](https://github.com/vllm-project/semantic-router/pull/5588)
on 336 SemiAnalysis sessions with 79,036 main requests. Each 64-token hash
represents a chained prefix. The leading previously seen blocks estimate
the cache available to the same model. This assumes no eviction.

| Historical rule | Turns | Sessions | Median reusable tokens |
| --- | ---: | ---: | ---: |
| Previous prefix preserved | 43,921 | 336 | 168,064 |
| Prefix broken, then continued | 5,796 | 334 | 103,040 |
| Half-drop against running peak (#5588) | 60 | 37 | 21,888 |
| Half-drop against rolling length (#5371) | 56 | 37 | 21,888 |

Of 34,779 prefix breaks, 5,796 had at least 4,096 tokens and a follow-up
reusing at least 90% of the current blocks. The half-drop rules require
that same length and follow-up, an unchanged model, under 50% reuse and
a prompt at most half the reference length. The rolling rule updates on
a qualifying restart or a long prompt at least half its current reference.
The peak never shrinks. It includes all 56 rolling events and four more.

The rolling estimate is 0.167 candidates per session, 0.71 per thousand
main requests and 1.49% of uncached tokens after first turns. The traces
lack task IDs and true restart labels, so the rate per distinct coding run
is unknown. Splitting sessions at each candidate gives 56 / (336 + 56) =
0.143 candidates per segment. The follow-up check uses a future request
and belongs only in retrospective analysis.

### What the provider actually cached

The first implementation request read zero cached tokens in both branches
of 95/96 main pairs. The exception was the Plus stay on Django 11138,
which read 2,187 tokens. In the pilot, all 20 pairs read zero after
compaction. The 21,888-token historical median measures potential reuse
on a different workload.

Four pilot checkpoints (Flask and xarray-3677, both origins) also had a
first-call control with the original history. Staying read 0, 2,182,
2,183 and 2,183 cached tokens. Switching replaced all 6,548 cached reads
with writes. The controls ran after the pairs and could see different
cache warmth. In a continuous client with a neutral 540-line prompt,
ordinary stays read 2,180 and 2,184 tokens. The ordinary switches and
all four post-compaction requests read zero.

## Reproduction

From this directory, Python 3.10+ can recompute the paired tables without
a network connection. The script reads the published aggregates. Collecting
new pairs requires the task protocol below and access to both backends.
The optional client check uses Linux, bubblewrap and the native Claude Code
executable. It needs no API key.

```sh
python3 restart_switch.py
python3 probe.py "$(command -v claude)" --repeat 10
```

To include the [hash-only dataset](https://huggingface.co/datasets/semianalysisai/cc-traces-weka-with-subagents-060526),
download it outside the checkout and verify it before use.

```sh
set -eu
tmp=$(mktemp -d)
trap 'rm -f "$tmp/part" "$tmp/traces.jsonl" && rmdir "$tmp"' EXIT
rev=8a5df339ba3c31a48dd79a2f5ceb81e08679266b
url=https://huggingface.co/datasets/semianalysisai/cc-traces-weka-with-subagents-060526
curl -fL "$url/resolve/$rev/traces.jsonl" -o "$tmp/part"
sha=954157040cbae47fef3bec70532bdb3406c75ed894e207e502461d70fa06639c
echo "$sha  $tmp/part" | sha256sum -c -
mv "$tmp/part" "$tmp/traces.jsonl"
python3 restart_switch.py --traces "$tmp/traces.jsonl"
```

### Task protocol

1. Use the instance IDs in [pairs.csv](pairs.csv) from
   [SWE-bench Verified](https://huggingface.co/datasets/SWE-bench/SWE-bench_Verified/tree/78f471bf655a3137b2e8a75af1501690ec009ec3).
   Check out the task's base commit in a container matching its repository,
   environment setup commit and version. Require a failing target, passing
   regressions and a passing reference patch. Of 34 new tasks screened,
   30 qualified. Before model calls we took the first 24 sorted by ID
   with Django last to limit its share (9/24). The sample spans six
   repositories with available test environments.
2. Run Claude Code 2.1.341 with thinking off and 1,600 output tokens per
   request. Route Messages through the standalone Router to Alibaba Cloud
   Model Studio Chat Completions, using `qwen3.7-plus-2026-05-26` and
   `qwen3.7-flash-2026-07-15`. Allow Read, Grep, Glob and Edit. Mount the
   base checkout read-only for investigation. Withhold the reference patch
   and evaluation tests.
3. Give the agent the issue and an index of Python modules and definitions
   followed by source excerpts, in path order, up to 80,000 UTF-8 bytes
   in total for the index and excerpts. Ask for the relevant code and a
   fix in under 180 words. Allow eight turns, removing tools on the eighth
   request, with a text-only wrap-up if needed. Start a separate
   investigation for each origin and trigger.
4. For **manual**, send `/compact` on the origin and copy the compacted
   session. For **auto**, copy the session before compaction and set
   `CLAUDE_CODE_AUTO_COMPACT_WINDOW=100000` and
   `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=15` on resume. Leave them in effect
   throughout implementation. Claude Code decides when to compact from
   real provider usage. Record `PreCompact` and `PostCompact` with the
   trigger. Serve the same summary to both copies, checking the summary
   messages before replaying the response. Repeat for summary retries.
5. Give each branch its own Router and identical prior responses, client
   state and checkout paths. Ask both to fix the reported bug using Edit
   without changing tests. Allow 14 turns. Within each trigger and origin
   run stay first on 12 tasks and switch first on the other 12. Check
   that the first translated implementation requests match except for
   the model ID.
6. On the first main request after `PostCompact`, send
   `x-vsr-protection-release: 1` once to each Router. In priority routing,
   put the origin first by default. Rank the assigned model first for
   the implementation instruction starting with `Begin implementation now`.
   Both models remain eligible. Verify the release, previous model, selected
   model and usage against Replay and the provider. Check subsequent
   requests by class. [Compaction has its own model binding](../../../semantic-router/pkg/extproc/served_model_replay_test.go).
   Charge any later summary to the branch that triggered it.
7. Grade the patch on disk in a fresh offline container with the SWE-bench
   4.1.0 evaluation script and grader. Require all FAIL_TO_PASS and
   PASS_TO_PASS tests. Keep empty patches as failures and grade capped
   attempts. Retry interrupted runs as whole pairs. Report their count
   separately from the costs of the completed comparisons.

The main comparison used 1,781 provider calls, counting shared work once.
All 192 branches had an honored release and matched their assigned main
model. We graded 24 capped branches and 10 empty patches. Of 115 main
pair attempts, 19 were incomplete (12 provider throttles and seven
collection errors, including four attempts that applied the main-model
check to later summaries). The retained client stop on Django 11138 was
verified against Router completion events and provider usage. The
long-context check had one interrupted attempt before the 12 completed
pairs. The collection Router binary had SHA-256
`2cc756fa74a49100de934dc10241096f4c333198190e3c7c6f4d974d2599dd0d`.

### Reading the data

Each row aggregates one phase for a cohort, task and starting model.
`shared` includes investigation and the initial summary. Both strategies
pay this cost in full, although the study collected it once. `stay` and
`switch` contain the main continuations. `summary_*` covers later summary
requests on their own model. `extra` counts later completed compactions.
`hint` records the compaction header on the first main continuation.
`boundary_prompt` gives the first summary input on shared rows and the first
implementation input on the main branches. The pilot lacks these fields.
`first_read` counts cache hits on the phase's first request. In the pilot,
`full_*` holds one full-history control call and `resume_*` records the
extra turns for branches that reached the limit.

The [list prices](https://help.aliyun.com/zh/model-studio/model-pricing)
in CNY per million input/output tokens are 2/8 for Plus and 0.2/0.8 for
Flash up to 32,000 input tokens. Longer Flash requests cost 0.6/2.4.
The `high_*` fields are the subset of each phase's totals attributable
to those calls. All prompts stayed below 256,000 tokens.
[Explicit cache reads and writes](https://help.aliyun.com/zh/model-studio/context-cache)
cost 10% and 125% of the input rate. Subtract both from input before
pricing uncached tokens. The estimates use observed usage and exclude
discounts, aborted attempts and benchmark infrastructure.

For success, subtract exact binomial bounds on the two discordant
probabilities with a Bonferroni adjustment (0.0125 per tail). For cost,
use the 2.5th and 97.5th percentiles of the mean paired difference
over 10,000 task resamples, seed 5540. Intervals are per row and assume
independent tasks. Tasks share repositories and each arm ran once.

## Recommendation

**Defer automatic re-routing.** Keep the current model by default.
The cheaper continuation saves money, but the success intervals still
allow meaningful losses. A backend upgrade costs more with no consistent
benefit in these runs.

If a larger workload supports a switch, consider one re-selection on the
first main request after a confirmed compaction for the current session
or agent key. Keep the tool-loop, non-portable-state and release-interval
checks. A release can select the same model. Avoid releasing on a prefix
break alone or changing other agents' bindings.
