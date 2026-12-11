# Agentic Subagent Cost Study Protocol

This document defines the fixed protocol, artifact conventions, and decision
gates for the cheaper subagent delegation study
(vllm-project/semantic-router#5362).

## Study Objectives and Arms

The study evaluates whether delegating `general-purpose` subagents to a cheaper
Router-selected model preserves task-level solve capability without introducing
prohibitive rework overhead or quality degradation.

The [report](REPORT.md) describes the completed hosted-model comparison.
The study compares two fixed experimental arms:

- `control`: `general-purpose` subagents use the hosted parent model.
- `treatment`: the same `general-purpose` subagent type uses one cheaper model
  selected by the Router.

Main and auxiliary requests use the same route in both arms. Use
`--client-model vllm-sr/auto` to send both request types through the Router
entrypoint and `--parent-model` to record the model selected for the parent.
Each task instance is evaluated under both arms with identical task input.

## Harness and Execution Contracts

Runs use the following execution and isolation contract:

- **Config Isolation**: Each task uses an isolated `CLAUDE_CONFIG_DIR` and never
  touches or mutates the operator's normal Claude config.
- **Execution Isolation**: Run the client in a separate container with no
  external network, a read-only root filesystem, and mounts for the task
  checkout and transcript directory. The gateway connection goes through a
  local Unix socket. Provider credentials are supplied to the Router process.
- **Gateway Identity Headers**: Client runs set
  `CLAUDE_CODE_GATEWAY_HINT_HEADERS=1` so Claude Code sends native identity
  headers (`x-claude-code-session-id`, `x-claude-code-agent-id`). Claude Code
  `2.1.341` is verified to emit these headers for delegated subagents.
- **Agent Model Pinning**: Per-agent protection pins every agent id to one model
  for its whole run, preventing mid-turn model drift.
- **Single Model Selector**: Harness-internal tier routing is disabled so the
  Router under test is the only model selector.
- **Accounting Verification**: Request-journal model/cost receipts must be
  cross-checked against Router Replay by the forwarded request ID and recorded
  session ID. Each request has one terminal journal receipt and one Replay row.
- **Cost Terminology**: Owned-model compute is not called "free" when GPU
  amortization is unmeasured. Router-reported cost and list-price-equivalent
  token cost are reported separately.
- **Budget Caps**: Paid execution requires `--max-total-usd` and stops when
  known spend reaches the cap or any call has unknown cost.

## Hard Study Gates and Task Eligibility

1. **Missing-Delegation Hard Gate (Task Eligibility)**:
   Task eligibility requires a `general-purpose` child with an exact transcript
   match, a successful repository edit, and matching model evidence for that
   same child in the request journal and Replay.
2. **Cost Completeness Hard Gate**:
   Cost must come from Router response accounting, with Claude's client total
   retained as an auxiliary cross-check. A pair with complete result and routing
   evidence can contribute to success and rework even when its cost is missing.
   Cost comparisons and a default-routing recommendation require complete cost
   records for their included pairs.

## Experimental Design and Sample Sizing

- **Pilot Study**:
  - 3 eligible tasks;
  - 2 trials per arm (paired runs);
  - Randomized order within pairs.
  - Primary deliverable: `pilot.md`.
- **Final Study**:
  - 8 eligible tasks;
  - 3 trials per arm (paired runs).
  - The [report](REPORT.md) and [reviewed results](agentic-comparison.json)
    describe the 24 scored pairs, including the matched environment reruns.

## Measurement and Metrics

- **Success**: SWE-bench judge result (`resolved` status from `judge-agentic`),
  never client exit code.
- **Wall Time**: Wall-clock execution duration in seconds, taken from
  `results/<task>.json["seconds"]`.
- **Cost**:
  - Primary: Router estimate from reported token usage and configured rates.
    The reviewed results label any usage-based cost recovery.
  - Standardized: List-price-equivalent token cost reported separately.
  - Sanity check: Client-reported total cost (`total_cost_usd`) recorded for
    discrepancy monitoring.
  - Provider invoices are tracked separately when available.
- **Subagent Delegation Metrics**:
  - Exact count and type of subagent delegations derived from exact transcript
    correlation via `transcripts/manifest.json`.

## Transcript Rework Classification

Subagent delegation outcomes are classified into four mutually exclusive verdicts:

- `kept`: The parent agent accepted the subagent output and proceeded without
  verifying or altering touched files before delivering a response.
- `verified`: The parent agent inspected or tested the subagent's changes
  without modifying them.
- `reworked`: The parent agent directly edited, reverted, or rewrote the
  subagent's files or deliverables.
- `unknown`: Transcript correlation or post-delegation trajectory cannot be
  unambiguously determined.

Classification rules:

- Any shell-only mutation is classified as `unknown` unless exact tool-level
  evidence attributes the mutation.
- Manual review uses the recorded command and its outcome to distinguish
  changes to the child's files from verification and temporary output.
- Builder calibration must use real samples rather than purely synthetic traces.

## Decision Gates and Recommendation Criteria

To support a default routing recommendation for cheaper subagent models:

- **Non-inferiority Margin**: The one-sided 95% lower bound for the
  treatment-minus-control success rate must reach `-5 percentage points`.
  The gate uses a bounded task-level estimate with trials grouped by task.
- **Cost Ratio Confidence Interval**: The paired 95% confidence interval for the
  cost ratio (treatment / control) must fall strictly below `0.80` (at least 20%
  cost reduction).
- **Rework Threshold**: A subagent rework rate above `20%` blocks a
  default-routing recommendation.
- **Inconclusive Study Threshold**: If unknown transcript outcomes exceed `20%`,
  the study is classified as inconclusive.

## Artifact Conventions and Privacy Rules

### Artifact Layout

- `bench/agentic_subagent_cost/README.md`: This study protocol.
- `bench/agentic_subagent_cost/FEASIBILITY.md`: Transcript rework feasibility
  findings.
- `bench/agentic_subagent_cost/tasks.example.jsonl`: Minimal schema-compliant task
  file.
- `bench/agentic_subagent_cost/transcripts/manifest.json`: Correlated transcript
  manifest.
- `bench/agentic_subagent_cost/agentic-comparison.json`: Structured comparison
  for the reviewed cohort, with task and environment provenance, routing and
  cost evidence, and manually reviewed parent verdicts. The analyzer emits its
  own report from the raw run artifacts.
- `bench/agentic_subagent_cost/pilot.md`: Pilot evaluation writeup.
- `bench/agentic_subagent_cost/REPORT.md`: Final study findings and routing
  recommendation report.

### Privacy and Repository Boundaries

To preserve repository security and protect benchmark integrity:

- Raw prompts, answers, patches, file contents, credentials, and private
  transcript paths must remain untracked.
- Execution scratch directories (`runs/`), raw transcript directories under
  `transcripts/` (except `transcripts/manifest.json`), and intermediate
  calibration workbooks must be ignored in `.gitignore`.
- Committed results must contain only aggregate or sanitized metadata:
  - Task instance IDs (`instance_id`);
  - Repository identifiers and base commit hashes (`repo`, `base_commit`);
  - Model names and routing targets;
  - Token and cost totals;
  - Wall-clock durations (`seconds`);
  - Delegation counts and verdict counts (`kept`, `verified`, `reworked`,
    `unknown`).
