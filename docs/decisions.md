# Decisions

Choices that shape this project and are not obvious from the code, each with its reason. The agent adds an entry when it chooses without the author; the author adds or confirms the others. An entry is not edited after it is accepted: a later decision gets a new entry that names the one it replaces.

Entry format:

```
## <date> — <the decision in one sentence>
- Decided by: author | agent
- Status: accepted | needs review | replaced by <date>
- Why: <the reason, and the option that was not taken>
- Consequence: <what follows for the code or the work>
```

## 2026-12-03 — The Claude API is the only model provider
- Decided by: author
- Status: accepted
- Why: one provider, one key and one adapter to keep correct. A second provider as a reserve was not taken: it would be code that runs only in a failure and is never exercised.
- Consequence: `src/brief/llm/anthropic_api.py` is the only adapter. A failure of one model is handled by the model order (`BRIEF_MODELS`), not by another provider.

## 2026-12-03 — The model order is the only retry policy
- Decided by: agent, after review; accepted by the author with the merge of pull request #16
- Status: accepted
- Why: with the SDK's own retries and its default timeout, one unreachable model could use up the run's time limit before the next model is tried.
- Consequence: one request may take at most 240 seconds, SDK retries are off, and three unreachable models still fit into one run.

## 2026-12-03 — No script that copies, uploads or prints a key is committed
- Decided by: author
- Status: accepted
- Why: the repository is public, and a helper of that kind invites use with a real key on a command line or in a log.
- Consequence: the key is set with the `put_secret` helper described in `infra/README.md`, which asks for the value. A personal helper stays in the ignored `.local/` folder.

## 2026-12-03 — Work enters as a confirmed draft and becomes an issue
- Decided by: author
- Status: accepted
- Why: requests are often dictated and hold several tasks; a draft that the author confirms catches a wrong reading before work starts. A task file that grows was not taken, because the issues already hold state and history.
- Consequence: `docs/process/README.md`, "How a task enters". `TASKS.md` is an inbox that is emptied.

## 2026-12-03 — The root checkout stays on main; one worktree per issue, at most two
- Decided by: author
- Status: accepted
- Why: separate folders per pull request were never removed and the root fell behind `main`. Two worktrees allow two sessions in parallel without that sprawl.
- Consequence: `docs/process/README.md`, "Checkouts"; the skill `start-session` removes a worktree after its pull request is merged and deployed.

## 2026-12-03 — The production check has two parts, and a worktree does not wait for the second
- Decided by: agent
- Status: needs review
- Why: nothing serves requests, so a release can only be confirmed by the deploy job and by the next scheduled run, which may be a day away. Waiting for the run before removing a worktree would keep finished work around and block the limit of two.
- Consequence: `start-session` removes the worktree once the deploy job succeeded and records the scheduled run separately when it has happened.

## 2026-12-03 — The README states the figures of the first test run on Claude and no longer those of the write-up
- Decided by: agent
- Status: needs review
- Why: issue #20 asks for run time and cost of a measured run on the current provider, and the only such run is the test run of 2026-12-03, started by hand. Waiting for a scheduled run was not taken: the issue names this run as the evidence, and a session does not start a run to obtain other figures. The run time is given as the time between start and stop of the container, because that is what was measured; the earlier sentence said "the task finished in", and how that was measured is not recorded.
- Consequence: the README names the date, the kind of run, the model, the token counts and the list price behind the cost, and says that the write-up on the portfolio site reports an earlier measurement. The write-up itself is out of scope of the issue; until it is updated, the two differ.

## 2026-12-13 — The number of stories never blocks a brief; a day without stories is not a failure
- Decided by: author
- Status: accepted
- Why: the scheduled run of 2026-12-13, a Sunday, accepted 5 stories, and the validator refused the email because fewer than 6 was an error. The run ended with exit code 1 and no brief was sent, although the 5 stories had passed every check. A short brief on a quiet day is worth more than none, and an empty day is a normal result of strict checks, not a defect.
- Consequence: `validate_email.py` reports a count outside 9 to 12 as a warning only. A run in which no story is accepted renders and sends nothing, ends with the delivery status `no-stories` and exit code 0, and the Slack notice says that there is no brief today. The compose prompt no longer names a minimum. All other rules of the validator are unchanged, so a short brief can still be refused for another reason (for example when no tip can be built). A run without input (nothing collected, or no page read) is not such a day: it fails with `NoInput` and exit code 1, so an outage of the sources or the network is not reported as a quiet day.
