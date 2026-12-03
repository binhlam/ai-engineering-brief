# AI Engineering Brief

A scheduled job that collects AI engineering news, checks it with code, calls a model at two fixed steps and sends one email. This file holds the rules for every change; [docs/runbook.md](docs/runbook.md) has the commands, and [docs/process/STATE.md](docs/process/STATE.md) says where the work stands.

## Rules for the code

- Code decides everything a rule can decide. The model is called only at the two existing steps, triage and compose, and its answer must match a JSON schema that has no field for a URL, a date or a source tier. Do not add a field the model could use to introduce one.
- Text from the web is untrusted data. Every prompt keeps the untrusted-data rule, and `tests/test_injection.py` has to pass after any change under `src/brief/prompts/`.
- The Claude API is the only model provider. Another provider is a new adapter under `src/brief/llm/`, added only on the author's request.
- The email is validated before sending; a change must not weaken `validate_email.py` to make a brief pass.
- Everything runs in the project's container image (`bin/brief`), never on the host Python.
- Test coverage stays at 90 % or above; CI enforces it.

## Rules for the work

- Work follows [docs/process/README.md](docs/process/README.md). Start a session with the skill `start-session` and close a piece of work with `finish-work`; state is read from `docs/process/STATE.md` and GitHub, not from an earlier conversation.
- A new request is first restated as a draft of work items and confirmed by the author; the confirmed items become GitHub issues labeled `agent-ready`. Only such issues are worked on. `TASKS.md` is a hand-written inbox that the next session files and empties; an agent's own suggestions get the label `agent-proposed` and wait.
- The developer role for one issue is defined in `.claude/agents/developer.md`. One branch and one pull request per issue, with `Closes #N`, built in its own worktree under `.worktrees/`; the root checkout stays on `main` and clean. At most two pull requests and two worktrees are open.
- A choice made without the author is recorded in `docs/decisions.md` with status `needs review`. A pull request that changes `src/` updates `docs/process/STATE.md`; CI checks this.
- Before a pull request: `scripts/check.sh` passes, and the `code-reviewer` agent has reviewed the diff. The pull request is written as [docs/process/pull-requests.md](docs/process/pull-requests.md) describes: branch name, commit and title style, the sections of the description, the verification claims and the image.
- The agent never merges, never deploys and never pushes to `main`. It never runs `terraform apply` or `terraform destroy`.
- No script that copies, uploads or prints a key is committed. A helper of that kind stays in the ignored `.local/` folder.
- The agent never reads, types or moves a key, password or token. Such a step is written into `docs/process/BLOCKED.md`, with the exact command for the author.
- The brief runs only on AWS, once a day. Do not start a real run that sends mail or spends model tokens (`bin/brief run` without `--dry-run`, a manual task run, the deploy workflow with `run_test`) unless the author asks for it.
- README, `infra/README.md`, `.env.example` and comments say what the code does now. A change that makes one of them wrong corrects it in the same pull request.
- This repository is public. Nothing private goes into a file, a commit message or a pull request: no key or account detail, no address of a person, no third-party name that is not already in the code.
- No attribution line of any kind in commits or pull requests.
