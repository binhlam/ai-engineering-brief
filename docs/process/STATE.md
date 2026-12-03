# State

Rewritten at the close of every working session. It says what is true now; history is in Git and in the pull requests. Every claim names how it was verified: fixtures, live service, merged, or production. This repository is public, so nothing private is written here.

## Last session: 2026-12-03

### Released

| Pull request | What it did | Verified |
| --- | --- | --- |
| #16 | The two model steps call only the Claude API, with an ordered model list; the other provider's adapter, settings and parameter are removed | Merged on 2026-12-03 (commit `d081d6c`). Deployed: the job `deploy / deploy` of that commit succeeded (read from GitHub). Live service: the test run below made both model requests on the Claude API. The author applied Terraform after the merge (reported in issue #20, not read from AWS by the agent): the task definition names five secrets, and the former provider's parameter no longer exists. **Open:** the first scheduled run |
| #19 | The development process: task intake, roles, developer agent, the skills `start-session` and `finish-work`, checkouts, decisions, inbox, `process-check` in CI. No pipeline code | Merged on 2026-12-03 (commit `3ffb399`). Deployed: the job `deploy / deploy` of that commit succeeded (read from GitHub). `process-check` is one of the required status checks of `main` (read from GitHub). **Open:** the first scheduled run |

**Test run on AWS, 2026-12-03.** The author started the `deploy` workflow with `run_test` on commit `3ffb399` (workflow run 47186766402). The agent read from GitHub that this run and its `deploy` job succeeded; the job waits for exit code 0 of the task. The figures of the run are those the author reported in issue #20; the agent did not read them from AWS:

- Container: started 19:36:39 UTC, stopped 19:37:59 UTC (1 minute 20 seconds), exit code 0.
- Model: `claude-opus-5-5` answered both steps, no model was skipped. Triage used 23,066 input and 1,154 output tokens, compose 52,188 input and 3,339 output tokens. No prompt caching, no batch requests.
- Content: 4,228 items collected, 24 pages read in full, 8 stories accepted, 12 rejected by the model, 2 dropped by code. Validation passed with one warning (8 stories, target 9 to 12). The mail service returned `sent`. One source answered with HTTP 429. The counts are given as reported; accepted, rejected and dropped add up to 22, and the issue does not say what happened to the other 2 of the 24 pages.
- Cost of the two model requests at the list price of that day ($4 per million input tokens, $20 per million output tokens): 75,254 input tokens are $0.30 and 4,493 output tokens are $0.09, together $0.39.

A test run is not the scheduled run: it is started by hand, its mail is marked `[AWS TEST]`, and it neither reads nor writes the marker of the day. The second part of the production check of #16 and #19 is therefore still open.

### Open pull requests

| Pull request | Branch | What it does | Verified | Waits for |
| --- | --- | --- | --- | --- |
| #21 | `docs/run-figures-first-claude-run` | Issue #20: the README states run time and cost from the test run on the Claude API; `infra/README.md` describes the secrets after the apply; `BLOCKED.md` drops the two steps the author has done; this page records the release of #19 and the test run | Documentation only, no code or test changed. `scripts/check.sh` passed locally (fixtures; no model call, nothing on AWS). Reviewer: `ok`, two questions and one minor finding, all three answered in the branch. The figures are those of issue #20; no run was started to obtain others | Author: review and merge |

### Next steps for the agent

1. After the first scheduled run (07:00 Europe/Berlin): record its result here for #16 and #19 (exit code, which model answered). A session without AWS credentials asks the author for the run's notice.
2. One dry run per model (`BRIEF_MODELS=<one model>`) only when the author asks for it; it spends tokens.

### Known gaps

- `pyproject.toml` names `anthropic` without a lower version bound, although the adapter needs a recent SDK.
- An apply of Terraform registers a task definition on the image tag `latest`, which replaces the revision pinned by the pipeline until the next deployment (described in `infra/README.md`).
- Whether the Terraform apply came before or after the test run is not recorded. If it came after, the schedule starts a task definition revision registered by Terraform (image tag `latest`, the same image) that the test run did not use; the first scheduled run settles this.
- The developer agent and the two skills are on their first real issue (#20); the loop has not yet gone through merge and release.
- Only `claude-opus-5-5` has answered a live request. Whether the other two models of the default order accept the same request body has not been tried live.
- The README figures come from one test run with 8 stories. A scheduled run with more stories, or one in which a later model of the order answers, will differ in run time and cost.
- The write-up on the portfolio site still reports the earlier measurement; it is outside this repository and outside issue #20.
- `scripts/check.sh` builds images under fixed names, so two sessions cannot run it at the same time.
