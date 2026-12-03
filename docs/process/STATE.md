# State

Rewritten at the close of every working session. It says what is true now; history is in Git and in the pull requests. Every claim names how it was verified: fixtures, live service, merged, or production. This repository is public, so nothing private is written here.

## Last session: 2026-12-03

### Released

| Pull request | What it did | Verified |
| --- | --- | --- |
| #16 | The two model steps call only the Claude API, with an ordered model list; the other provider's adapter, settings and parameter are removed | Merged on 2026-12-03 (commit `d081d6c`). Deployed: the job `deploy / deploy` of that commit succeeded, and the task definition names the image built from it. **Open:** no scheduled run has happened since the merge, so the code has not yet made a live Claude request on AWS |

### Open pull requests

| Pull request | Branch | What it does | Verified | Waits for |
| --- | --- | --- | --- | --- |
| #19 | `feat/development-process` | Brings the working rules of #17 to `main` and completes the process (issue #18): task intake, roles, developer agent, the skills `start-session` and `finish-work`, checkouts, decisions, inbox, `process-check` in CI | `scripts/check.sh` passed locally; `check-state-updated.sh` run on real refs. No pipeline code changes. Not verified: a developer session that follows the process on its own | Author: review and merge |

Pull request #17 shows as merged, but it was merged into the branch of #16 after that branch had been merged, so its files never reached `main`. #19 contains them.

### Next steps for the agent

1. After the first scheduled run on the Claude code: record its result here (exit code, which model answered), compare its run time and cost with the figures in the README and correct them if they differ.
2. After #19 is merged: confirm the deploy job, remove the worktree, and take the first `agent-ready` issue through the full loop.
3. One dry run per model (`BRIEF_MODELS=<one model>`) only when the author asks for it; it spends tokens.

### Known gaps

- `pyproject.toml` names `anthropic` without a lower version bound, although the adapter needs a recent SDK.
- An apply of Terraform registers a task definition on the image tag `latest`, which replaces the revision pinned by the pipeline until the next deployment (described in `infra/README.md`).
- Whether all three models of the default order accept the same request body has not been tried live.
- The developer agent and the two skills have not been run on a real issue.
- `scripts/check.sh` builds images under fixed names, so two sessions cannot run it at the same time.
