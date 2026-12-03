# State

Rewritten at the close of every working session. It says what is true now; history is in Git and in the pull requests. Every claim names how it was verified: fixtures, live service, merged, or production. This repository is public, so nothing private is written here.

## Last session: 2026-12-03

### Open pull requests

| Pull request | Branch | What it does | Verified | Waits for |
| --- | --- | --- | --- | --- |
| #16 | `feat/claude-only-model-chain` | The two model steps call only the Claude API, with an ordered model list; the other provider's adapter, settings and parameter are removed | Fixtures: the test suite passes locally and in CI. The Claude key is stored in Parameter Store and the old provider's parameter is blanked (parameter versions and times read with `describe-parameters`, no values). Not verified: any live Claude request of this code, the image on AWS, `terraform plan` | Author: review and merge |
| working rules (this branch) | `feat/agent-working-rules` | `CLAUDE.md`, this page, the runbook, the `code-reviewer` agent, `scripts/check.sh` | `scripts/check.sh` passed locally | Author: review and merge after #16 |

### Review of #16

The `code-reviewer` agent reviewed `origin/main...feat/claude-only-model-chain`. Verdict: fix-before-merge, no blocker in the code. Fixed in commit `7664797` on that branch: the request timeout and the SDK retries (the defaults could use up the run's time limit on one model), detection of connection errors, the handling of an empty or outdated model setting, a stale docstring, and the rollout order in `infra/README.md`. The helper script that copied the key was removed from the change afterwards, on the author's decision that no key-copying script is committed.

Open after the review: whether all three models accept the same request body, and the run time and cost figures in the README, which come from the earlier measured run.

### Waits for the author

1. After merging #16: `terraform apply` in `infra/terraform`, at a time when no deployment is running.

### Next steps for the agent

1. After #16 is merged: confirm the `deploy` job succeeded, then confirm the next scheduled run (Slack notice, exit code 0, which model answered). Record it here.
2. After the first Claude run: compare its run time and cost with the figures in the README and correct them if they differ.
3. One dry run per model (`BRIEF_MODELS=<one model>`) only when the author asks for it; it spends tokens.

### Known gaps

- `pyproject.toml` names `anthropic` without a lower version bound, although the adapter needs a recent SDK.
- An apply of Terraform registers a task definition on the image tag `latest`, which replaces the revision pinned by the pipeline until the next deployment (described in `infra/README.md`).
