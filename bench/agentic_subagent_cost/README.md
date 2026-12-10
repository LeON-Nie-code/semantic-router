# Agentic Subagent Cost Study Protocol

This document defines the fixed protocol, artifact conventions, and decision
gates for the cheaper subagent delegation study
(vllm-project/semantic-router#5362).

## Study Objectives and Arms

The study evaluates whether delegating `general-purpose` subagents to a cheaper
Router-selected model preserves task-level solve capability without introducing
prohibitive rework overhead or quality degradation.

The study compares two fixed experimental arms:

- `control`: `general-purpose` subagents use the hosted parent model.
- `treatment`: the same `general-purpose` subagent type uses one cheaper model
  selected by the Router.

Main routing and auxiliary/housekeeping routes are identical across both arms,
and `ANTHROPIC_SMALL_FAST_MODEL` is explicitly configured to the parent model.
Each task instance is evaluated under both arms with identical task input.

## Harness and Execution Contracts

Runs use the following execution and isolation contract:

- **Config Isolation**: Each task uses an isolated `CLAUDE_CONFIG_DIR` and never
  touches or mutates the operator's normal Claude config.
- **Gateway Identity Headers**: Client runs set
  `CLAUDE_CODE_GATEWAY_HINT_HEADERS=1` so Claude Code sends native identity
  headers (`x-claude-code-session-id`, `x-claude-code-agent-id`). Claude Code
  `2.1.341` is verified to emit these headers for delegated subagents.
- **Agent Model Pinning**: Per-agent protection pins every agent id to one model
  for its whole run, preventing mid-turn model drift.
- **Single Model Selector**: Harness-internal tier routing is disabled so the
  Router under test is the only model selector.
- **Accounting Verification**: Request-journal model/cost receipts must be
  cross-checked against Router Replay joined by injected `x-request-id`; response
  headers alone are not the run record.
- **Cost Terminology**: Owned-model compute is not called "free" when GPU
  amortization is unmeasured. Router-reported cost and list-price-equivalent
  token cost are reported separately.
- **Budget Caps**: Paid execution requires `--max-total-usd` and stops when
  known spend reaches the cap or any call has unknown cost.

## Hard Study Gates and Task Eligibility

1. **Missing-Delegation Hard Gate (Task Eligibility)**:
   Task eligibility requires at least one exactly correlated `general-purpose`
   child that performs a repository write. Missing, ambiguous, read-only, and
   non-builder delegations do not count because they do not prove that a builder
   was substituted.
2. **Cost Completeness Hard Gate**:
   Cost must come from Router response accounting, with Claude's client total
   retained only as an auxiliary cross-check. All evaluated runs must have complete
   accounting. Router-reported cost and list-price-equivalent token cost must be
   reported separately.

## Experimental Design and Sample Sizing

- **Pilot Study**:
  - 3 eligible tasks;
  - 2 trials per arm (paired runs);
  - Randomized order within pairs.
  - Primary deliverable: `pilot.md`.
- **Final Study**:
  - 8 eligible tasks;
  - 3 trials per arm (paired runs).
  - Primary deliverables: `REPORT.md` and `agentic-comparison.json`.

## Measurement and Metrics

- **Success**: SWE-bench judge result (`resolved` status from `judge-agentic`),
  never client exit code.
- **Wall Time**: Wall-clock execution duration in seconds, taken from
  `results/<task>.json["seconds"]`.
- **Cost**:
  - Primary: Router-reported cost from gateway response accounting.
  - Standardized: List-price-equivalent token cost reported separately.
  - Sanity check: Client-reported total cost (`total_cost_usd`) recorded for
    discrepancy monitoring.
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
- Builder calibration must use real samples rather than purely synthetic traces.

## Decision Gates and Recommendation Criteria

To support a default routing recommendation for cheaper subagent models:

- **Non-inferiority Margin**: The treatment arm success rate must not fall below
  the control arm by more than `-5 percentage points` (absolute difference).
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
  results across arms and trials.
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
