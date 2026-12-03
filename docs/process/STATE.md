# State

Rewritten at the close of every working session. It says what is true now; history is in Git and in the pull requests. Every claim names how it was verified: fixtures, live service, merged, or production. This repository is public, so nothing private is written here.

## Last session: 2026-12-03

### Open pull requests

| Pull request | Branch | What it does | Verified | Waits for |
| --- | --- | --- | --- | --- |
| #16 | `feat/claude-only-model-chain` | The two model steps call only the Claude API, with an ordered model list; the other provider's adapter, settings and parameter are removed | Fixtures: the test suite passes locally and in CI. Not verified: any live Claude request, the image on AWS, `terraform plan`, `infra/set_model_key.sh` (never executed) | Author: the key step below, then review and merge |
| working rules (this branch) | `feat/agent-working-rules` | `CLAUDE.md`, this page, the runbook, the `code-reviewer` agent, `scripts/check.sh` | `scripts/check.sh` passed locally | Author: review and merge after #16 |

### Review of #16

The `code-reviewer` agent reviewed `origin/main...feat/claude-only-model-chain`. Verdict: fix-before-merge, no blocker in the code. Fixed in commit `7664797` on that branch: the request timeout and the SDK retries (the defaults could use up the run's time limit on one model), detection of connection errors, the handling of an empty or outdated model setting, the key script's parsing and error handling, a stale docstring, and the rollout order in `infra/README.md`. One finding was not changed on purpose: the key script blanks the old provider's key in the same step.

Open after the review: whether all three models accept the same request body, and the run time and cost figures in the README, which come from the earlier measured run.

### Waits for the author

1. Before merging #16, with AWS credentials: `infra/set_model_key.sh <env-file>`. The released image has no other provider; without a real key the next run stops at setup.
2. After merging #16: `terraform apply` in `infra/terraform`, at a time when no deployment is running.

### Next steps for the agent

1. After #16 is merged: confirm the `deploy` job succeeded, then confirm the next scheduled run (Slack notice, exit code 0, which model answered). Record it here.
2. After the first Claude run: compare its run time and cost with the figures in the README and correct them if they differ.
3. One dry run per model (`BRIEF_MODELS=<one model>`) only when the author asks for it; it spends tokens.

### Known gaps

- `pyproject.toml` names `anthropic` without a lower version bound, although the adapter needs a recent SDK.
- An apply of Terraform registers a task definition on the image tag `latest`, which replaces the revision pinned by the pipeline until the next deployment (described in `infra/README.md`).
