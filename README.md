# AI Engineering Brief

A daily email of verified AI-engineering news. Code does the collecting and the checking; a
model does only what needs judgment: choosing what is worth reading and writing the summaries.

```
feeds (RSS/Atom, sitemap, HN, arXiv) ──► date window ─► keyword score ─► merge duplicates ─► shortlist (≤80)
   window = since the last sent brief (24-72 h); URLs sent in the last 7 days dropped ─┘          │
                                                       model: TRIAGE (titles + feed text) ◄──────┘
                                                                 │ ~20 ids
            fetch pages ─► text, date, consent/paywall check, official original of press reports
                                                                 │
                                    model: COMPOSE (article text) ─► verified selection + writing
                                                                 │
   code enforces rules (URLs/dates/tiers from code, press needs an official source) ─► thumbnails
                                                                 │
                      render (approved template) ─► validate (gate) ─► deliver (outbox | SMTP | SES)
                                                                 │
                                    history/<day>.json (local + S3): the stories that went out
```

No repeats across days: every sent brief records its stories (canonical URLs, titles, which one
led) in `history/<day>.json`, read back by key on the next runs, so no database is needed. Code
drops a candidate whose URL, or the URL of coverage merged into it, was sent in the last 7 days.
The same news under a new URL is a judgment call, so both model steps get `recently_covered`;
compose ranks the 3 most significant new stories in `top_ranking`, and code puts the first one
that passed its checks and does not look covered on top, so two briefs never lead with the same
story.

## How I built this

I designed this project and reviewed it; most of the code was written by an AI coding agent
working from my specifications.

- **What I decided:** where rules end and a model is needed, the two bounded model steps and
  their JSON contracts, the rule that URLs, dates and source tiers come from code rather than
  the model, and the AWS setup (a scheduled Fargate task instead of an always-on host).
- **What I checked:** I reviewed the changes, kept the unit tests, the prompt-injection checks
  and the email rendering tests in CI, and verified the scheduled runs in AWS and Langfuse.

## Ports and adapters

| Port | Local (today) | Cloud (later) |
|---|---|---|
| `llm.LLM` | `HandoffLLM`: writes `runs/<date>/llm/<task>.request.md`; the Claude Code scheduled task answers it on the subscription | `AnthropicLLM`: one Claude API call per task with structured output (`--llm api`, needs `ANTHROPIC_API_KEY`) |
| `mail.Mailer` | `OutboxMailer`: writes `outbox/email.json` for the Gmail connector | `SesMailer`: Amazon SES v2 API with the task role (`--mail ses`); `SmtpMailer`: Gmail app password or SES SMTP (`--mail smtp`) |
| run store | the run folder and `runs/sent/<date>` on the local disk | `S3RunStore`: sent marker and a copy of every run folder in S3 (`BRIEF_S3_BUCKET`) |
| run notice | none (the Claude Code session reports) | `SlackNotifier`: one message per run (`SLACK_BOT_TOKEN`, `BRIEF_SLACK_CHANNEL`) |
| run trace | none (`observe.Observer()`, a no-op) | Langfuse, when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set (works locally too) |

Prompts and JSON schemas live in `src/brief/prompts/` and are identical for both adapters.
Switching to the API means changing `--llm handoff` to `--llm api`; nothing else changes.

`--llm api` chooses the provider from the keys present: Claude when `ANTHROPIC_API_KEY` holds a real
key, otherwise Gemini (`GEMINI_API_KEY`); with both, Claude runs first and Gemini is the reserve.
Empty values, `UNSET` and `placeholder…` count as not set, so changing provider is a key change only.

## Usage

Everything runs in an Amazon Linux 2023 container (arm64, Python 3.11), the same OS family as
the AWS hosts; the host's own Python is not used. `bin/brief` builds the image on first use and
mounts the run folder at the same absolute path, so the paths it prints are valid on the host.

```bash
bin/brief build                                   # build runtime + test images
bin/brief test                                    # unit tests with coverage, inside the container
bin/brief --to you@example.com run                # exit 10 = a model answer is needed (hand-off)
bin/brief run --dry-run                           # build and validate, never deliver
bin/brief reset --from compose                    # redo a stage and everything after it
ANTHROPIC_API_KEY=... bin/brief --to you@example.com run --llm api --mail smtp   # fully automatic
brief run --llm api --mail ses                    # the AWS task: see "AWS run" below
```

Flags of `run`: `--llm handoff|api`, `--mail outbox|smtp|ses`, `--dry-run`, `--fresh`.

Exit codes of `run`: 0 finished, 10 model answer needed, 11 the model API failed, 1 failed
(validation, error, or the run time limit), 3 already sent today.

Environment:

| Variable | Meaning |
|---|---|
| `BRIEF_TO` | recipient (same as `--to`) |
| `BRIEF_HOME` | folder with the daily run folders, default `./runs` |
| `BRIEF_LLM`, `BRIEF_MAIL` | defaults for `--llm` and `--mail` |
| `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `BRIEF_LLM_PROVIDER`, `BRIEF_MODEL`, `BRIEF_EFFORT`, `BRIEF_GEMINI_MODELS` | model API (`--llm api`) |
| `BRIEF_SMTP_HOST`, `BRIEF_SMTP_PORT`, `BRIEF_SMTP_USER`, `BRIEF_SMTP_PASSWORD` | `--mail smtp` |
| `BRIEF_MAIL_FROM` | sender address for `--mail smtp` and `--mail ses` (for SES: a verified identity) |
| `AWS_REGION` | region of SES and S3 for `--mail ses` and the run store |
| `BRIEF_SUBJECT_PREFIX` | text put in front of the email subject, for example `"[AWS TEST] "`. Default empty. **A non-empty prefix marks a test run: it ignores the "already sent today" marker and does not write one** (local file and S3), so a test can never block or be blocked by the real brief of the day |
| `BRIEF_S3_BUCKET` | turns the S3 run store on (see below). Unset: nothing touches S3 |
| `SLACK_BOT_TOKEN` + `BRIEF_SLACK_CHANNEL` | both set: one Slack message after every run. The channel is a name such as `my-channel`; the bot must be a member |
| `BRIEF_MAX_SECONDS` | hard limit for one run in seconds; `0` = none. Default: none, except 2700 (45 min) for `--llm api` with `BRIEF_S3_BUCKET` set |
| `LANGFUSE_PUBLIC_KEY` + `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL`, `LANGFUSE_CAPTURE_CONTENT` | both keys set: the run is traced in Langfuse (see "Observability") |

None of the five from `AWS_REGION` to `BRIEF_MAX_SECONDS` is set on a local run, so the local behaviour is the one described above.

## Observability

With `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` set (in `.env` locally, in the task environment
on AWS), every `brief run` is one trace in [Langfuse](https://langfuse.com). Without both keys
nothing is loaded and nothing is sent; empty values, `UNSET` and `placeholder…` count as not set.
`src/brief/observe.py` is the only place that talks to the SDK (`langfuse>=5.2,<6`, the optional
dependency group `observability`, installed in the runtime and test images).

**What is traced**

- One trace per run, named `ai-brief-run`. Tags: `ai-brief`, `aws` (with `BRIEF_S3_BUCKET`) or
  `local`, and `test` when `BRIEF_SUBJECT_PREFIX` is set. Metadata: run date, the two prompt
  versions, dry-run flag, and a release id when `BRIEF_RELEASE`, `BRIEF_IMAGE` or `GITHUB_SHA` is in
  the environment. The processes of one day (a hand-off run is three) share the session
  `ai-brief-<date>`.
- One span per code stage with counts only: `collect` (items collected, shortlisted, failed
  sources), `deep-read` (pages read, pages usable), `assemble` (stories accepted, dropped by code
  with a count per reason, rejected by the model, thumbnails), `render-validate` (validation result
  and its error texts), `deliver` (status and transport). A stage answered from the run folder is
  marked `cached`.
- One generation per model call (`triage`, `compose`): the model that answered, the adapter, the
  prompt version, token usage and the duration. Gemini's thinking tokens and cached tokens are
  reported in their own buckets (`output_reasoning_tokens`, `input_cached_tokens`) and taken out of
  `output` and `input`. Providers and Gemini models that failed before the answer are in the
  metadata (`failed_providers`, `failed_models`); the duration includes those attempts. A stage
  already answered in the run folder makes no generation. With the hand-off adapter no model is
  called by this process, so the step is a plain span marked `adapter: handoff`.
- Scores on the trace: `stories_accepted`, `dropped_by_code`, `rejected_by_model`, `validation_ok`
  (1 or 0).
- The trace id and, when Langfuse answers the project lookup, the link are written to
  `report.json` (`trace`) and shown as a `Trace` line in the Slack notice.

**What is sent**

- By default also the model input (system prompt and the JSON built from the public news pages) and
  the model output of `triage` and `compose`: this is what shows why a story was chosen, and the
  brief processes public news text only. A text over 200,000 characters is cut, not refused.
- `LANGFUSE_CAPTURE_CONTENT=false`: token usage, counts and metadata only.
- Never: API keys, tokens, environment values, the email itself or the recipient address (it is
  removed from error texts before they are sent).

**Failure behaviour and how to turn it off**

Every SDK error is logged on stderr and ignored; tracing cannot change the result or the exit code
of a run. The client has its own tracer provider and is flushed before the process exits, also after
a failure, exit 11 and the time limit (with Langfuse unreachable this added about 3 s in a test
without network). To turn tracing off, remove either key; `LANGFUSE_BASE_URL` selects the region
(default `https://cloud.langfuse.com`, EU).

## AWS run

The brief also runs unattended as a scheduled ECS Fargate task (eu-central-1). There is no Claude
Code session and no Gmail connector there, so the container does everything itself:

```bash
brief run --llm api --mail ses
```

- **Mail**: `SesMailer` sends the same MIME message as SMTP (multipart/related, inline `cid:`
  images) through `sesv2:SendEmail` as raw content, from `BRIEF_MAIL_FROM`, with the task role.
- **Sent marker in S3**: the task starts with an empty disk every day, so
  `s3://$BRIEF_S3_BUCKET/sent/<YYYY-MM-DD>` (JSON) is the source of truth for "already sent
  today". It is checked before delivery (a marker gives status `skipped`, exit 3) and written
  after a sent mail, next to the local marker file. If the marker cannot be read (for example a
  missing permission), the run fails before sending rather than risk a second mail; if it cannot
  be written after a sent mail, the run still succeeds and reports `marker_error`. Test runs
  (`BRIEF_SUBJECT_PREFIX` set) skip both the check and the write.
- **Run folder in S3**: after every run, also a failed one, every file of the run folder is copied
  to `s3://$BRIEF_S3_BUCKET/runs/<date>/<UTC timestamp>/`. The folder holds feed candidates,
  article text, the model answers, the rendered email with its thumbnails and `report.json`; it
  holds no API key or token, but `report.json` and the rendered mail are personal content, so the
  bucket must stay private. An upload error is printed on stderr and written to the local
  `report.json` (`run_store.errors`); it never changes the exit code.
- **Slack notice**: one `chat.postMessage` per run. Success: date, delivery status, accepted
  stories per tier, model, tokens in/out, duration, S3 path. Failure: stage and error. A Slack
  error is printed on stderr and never changes the exit code.
- **Time limit**: after `BRIEF_MAX_SECONDS` the run is aborted with exit 1; the S3 copy and the
  Slack failure notice still happen.
- **Model API failure**: exit 11 as on a local run (there it triggers the hand-off fallback); on
  AWS it is a failed task, reported to Slack with the stage, and the run folder is still copied.

Task contract with the infrastructure (`infra/`): ECR repository `ai-engineering-brief`, ECS
cluster `ai-brief`, task family `ai-brief`, container `brief` with command
`["run","--llm","api","--mail","ses"]`, log group `/ai-brief`, and the environment `BRIEF_HOME=/tmp/runs`,
`BRIEF_S3_BUCKET`, `BRIEF_MAIL_FROM`, `BRIEF_SLACK_CHANNEL`, `BRIEF_SUBJECT_PREFIX`, `BRIEF_TO`,
`GEMINI_API_KEY`, `SLACK_BOT_TOKEN`, `AWS_REGION`, and optionally `LANGFUSE_PUBLIC_KEY`,
`LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL`, `LANGFUSE_CAPTURE_CONTENT` (not yet in `infra/`). The task role needs `s3:GetObject`,
`s3:PutObject` and `s3:ListBucket` on the bucket (without `ListBucket` S3 answers 403 instead of
404 for a missing marker and every run fails) and `ses:SendEmail` for `BRIEF_MAIL_FROM`.

### CI/CD

`.github/workflows/ci.yml` runs on every pull request and on `main`: workflow lint (actionlint),
unit tests with coverage in the Amazon Linux image, the Playwright layout tests, and the prompt
guard. On `main`, when all of them pass, it calls `.github/workflows/deploy.yml`, which can also be
started by hand (`workflow_dispatch`):

1. assume the role in the repository variable `AWS_DEPLOY_ROLE_ARN` through GitHub OIDC,
2. build the `runtime` image for linux/arm64 (QEMU + buildx on the standard x86 runner) and push
   it to ECR as `<git sha>` and `latest`,
3. register a new revision of the task definition `ai-brief` with that image,
4. with the input `run_test`: run the task once with `BRIEF_SUBJECT_PREFIX="[AWS TEST] "`, wait
   for exit code 0 and print the end of the CloudWatch log.

Repository variables: `AWS_DEPLOY_ROLE_ARN`, `AWS_SUBNET_IDS` (comma-separated),
`AWS_SECURITY_GROUP_ID`, optional `AWS_ASSIGN_PUBLIC_IP` (`ENABLED` by default; set `DISABLED` for
private subnets with a NAT gateway). Without `AWS_DEPLOY_ROLE_ARN` the deployment is skipped with a
notice and the workflow stays green. Every stage is posted to Slack by
`.github/scripts/notify-slack.sh` (repository secret `SLACK_BOT_TOKEN`).

## Configuration

- `src/brief/config/sources.json`: feeds, publisher tier, score bonus, per-source date window.
- `src/brief/config/topics.json`: keyword topics and weights.
- `src/brief/config/tiers.json`: which domains count as Official / Press / Social.

`render_email.py` and `validate_email.py` are the approved email template and its gate, carried
over unchanged from the earlier agent-only version.
