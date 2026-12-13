# Runbook

Commands to run, check, release and repair the brief. The AWS setup itself (Terraform, secrets, SES, the schedule) is described step by step in [infra/README.md](../infra/README.md) and is not repeated here.

## Run it locally

Everything runs in the same Amazon Linux image as on AWS; Docker is the only requirement.

```bash
bin/brief build                       # build the runtime and the test image
bin/brief run --llm api --dry-run     # full pipeline, no email is sent
```

A dry run still calls the model twice and therefore needs `ANTHROPIC_API_KEY` in the untracked `.env` (see `.env.example`) and spends tokens. The run folder with the rendered email is under `runs/`.

## Check a change

Run the checks inside the issue's worktree ([process/README.md](process/README.md), "Checkouts"), one run at a time on the machine: the images have fixed names.

```bash
scripts/check.sh --quick   # unit, injection and pipeline tests with the coverage gate
scripts/check.sh           # what CI runs: also the workflow lint, the runtime image and the email layout tests
```

No check calls the model or sends mail; the tests use fixtures. Screenshots of the email at phone, tablet and desktop width are written to `artifacts/ui/`.

## Release

A merge into `main` is the release. The workflow `ci` runs the checks again and then calls `deploy`, which builds the arm64 image, pushes it to ECR and registers a new revision of the task definition `ai-brief`. Nothing is restarted: the schedule starts the latest revision at 07:00 Europe/Berlin.

```bash
gh run list --branch main --limit 3 --json databaseId,conclusion,headSha,displayTitle
gh run view <id> --json jobs --jq '.jobs[] | {name, conclusion}'
```

The job `deploy / deploy` has to be `success`. When the repository variable `AWS_DEPLOY_ROLE_ARN` is not set, the job `not-configured` runs instead and nothing is deployed.

A release is verified in production by the next scheduled run: the Slack notice of the run, the email in the inbox, and exit code 0 of the task. To verify without waiting, the author starts the `deploy` workflow by hand with `run_test`; it runs the task once and sends a mail marked `[AWS TEST]`. A run that ends with the notice "no stories today" also has exit code 0, but it rendered and sent nothing, so it does not verify a release; wait for a run that sends.

## Roll back

Revert the pull request and merge the revert; the pipeline registers a revision with the earlier code. Two limits:

- Secrets in Parameter Store are not versioned by this repository. Code that needs a parameter which was removed later will stop with a "not set" error.
- Terraform changes are not rolled back by a revert of application code; they need their own `terraform apply`, which is the author's step.

## The model key

The task reads `/ai-brief/ANTHROPIC_API_KEY` from Parameter Store at every start. To set or rotate it, the author uses the `put_secret` helper from `infra/README.md`, section 3, with AWS credentials; it asks for the value, so the key is in no command line and no shell history:

```bash
put_secret ANTHROPIC_API_KEY
```

No build and no deployment is needed; the next run uses the new key. No script that copies a key from a file is kept in this repository. The model order is `BRIEF_MODELS`; see "The model key and the model order" in `infra/README.md`.

## Common failures

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| No email in the morning, Slack reports a failed run | Named in the Slack notice and in the task log | `aws logs tail /ai-brief --region eu-central-1 --since 2h`; fix the cause. The next scheduled run sends the brief |
| Run stops with "needs ANTHROPIC_API_KEY" or "not set" | The parameter holds its placeholder or `UNSET` | Author runs `put_secret ANTHROPIC_API_KEY` |
| Run report lists `failed_models` | A model was rate-limited, overloaded or unavailable and the next one answered | Nothing, unless it repeats daily; then check the model ids in `BRIEF_MODELS` |
| Email refused by the validator | A layout or content rule failed | Read the validator's message in the log; fix the renderer or the data, not the rule. The number of stories is not such a rule: a brief with fewer than 9 is sent with a warning. The other rules still apply to a short brief, for example a brief without a usable tip is refused |
| Run fails with `NoInput: no input to judge` | Nothing was collected or no page could be read: the sources or the network of the task failed | Read the counts in the message and `sources_failed` in the log; the next scheduled run sends the brief when the sources answer again |
| Slack says "no stories today, no email sent" | Input arrived, and no story passed the checks that day | Nothing to fix: the run ended with exit code 0 and wrote no marker. Read the counts (collected, shortlisted, rejected by the model, dropped by code) in `report.json` of the run folder on S3 only if this repeats on working days |
| `deploy` skipped | `AWS_DEPLOY_ROLE_ARN` is not set | See `infra/README.md` |
| Task never starts (`TaskFailedToStart`) | Image, network or a missing parameter | `aws ecs describe-tasks`, as shown in `infra/README.md`, section 5 |
| Coverage below 90 % in CI | New code without tests | Add the tests |
