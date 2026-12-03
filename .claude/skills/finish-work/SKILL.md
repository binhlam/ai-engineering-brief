---
name: finish-work
description: Close a piece of work on the AI Engineering Brief repository. Runs the full checks, runs the code-reviewer agent on the diff, updates the state, runbook, README and infra/README, then pushes the branch and opens the pull request. Use when the implementation of an issue is complete, or when asked to "finish", "open the PR" or "hand over".
---

# Finish the work

A pull request is opened only after every step below. A step that cannot be done is named in the pull request description; it is never skipped silently.

## 1. Checks

```bash
scripts/check.sh
```

Run it inside the issue's worktree, not in the root. All of it has to pass on the commit that will be pushed. `scripts/check.sh --quick` is for use while editing and does not count here. A test that fails for a reason outside the change is reported as such, with the output, not disabled.

## 2. Review

Start the `code-reviewer` agent with the base and head of the change (`origin/main...HEAD`). It is read-only and has not seen the implementation discussion, which is the point. If the reviewer cannot be started from this session, stop before the pull request and report; the assistant session runs the reviewer.

- `blocker` and `major` findings: fix them, run step 1 again, and run the reviewer again when the fix was not trivial.
- `minor` findings: fix them, or leave them with a reason.
- A finding that is wrong: keep it in the record with the evidence that it is wrong.

## 3. Records

- `docs/process/STATE.md`: what changed, how it was verified (fixtures, live service, or not verified), the reviewer's verdict, what is open.
- `docs/decisions.md`: every choice made without the author, with status `needs review`.
- `docs/runbook.md`, `README.md`, `infra/README.md` and `.env.example`: compare each statement about commands, flags, environment variables, models, run time, cost and limits with the change. Edit what became wrong. A figure that was measured (run time, cost per run) is changed only by a new measurement; when the change may have moved it, say so in `STATE.md` instead of guessing.
- `docs/process/BLOCKED.md`: remove entries that are settled; add what the author has to do before or after merging.

## 4. Pull request

Read `docs/process/pull-requests.md` before writing anything; it defines the branch name, the commit and title style, the sections of the description, the visual evidence and how it is uploaded. Then:

```bash
git push -u origin <branch>
gh pr create --base main --title "<what changes for a user of the system>" --body-file <file>
```

Then write the pull request's number into `docs/process/STATE.md`, commit, push, and read the checks of that last commit: `gh pr checks <number>`. The session stops on a commit whose checks it has read.

The description has the sections What changes (with `Closes #N`), Before merging, Verification, Review, Docs and Visual, each filled in or stated as empty. Open the pull request page once and confirm that the image and the issue link render. No attribution line of any kind goes into a commit or a pull request.

## 5. Stop

After the pull request is open and its checks are green, the session's work on this issue is over. Merging is the author's step; the merge releases the change, and the next scheduled run is its production check, which the next session records.
