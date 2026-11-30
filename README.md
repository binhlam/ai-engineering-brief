# AI Engineering Brief

A daily email with the AI engineering news that matters for my work, built as a scheduled job on AWS.

## The problem

I follow coding agents, new models, agent frameworks and data engineering. The useful news is spread
over dozens of blogs, release pages and forums, and a single day produces a few thousand items. I
wanted one short email each morning, but only with stories I can trust: each one must come from a
real source, carry a real publication date, and make a claim that the linked article actually states.

A language model alone is a poor fit for this. It can invent a link or a date, a sentence hidden in
an article can steer it, and the cost of a run is hard to predict. Reading and filtering by hand
takes too long.

## The solution

Code does everything a rule can decide, and a model is used only where reading is required.

- **Code** collects 38 sources (RSS/Atom feeds, a sitemap, Hacker News, arXiv), applies the date
  window, scores items against keyword topics, merges duplicates, fetches the pages and checks them.
- **The model** is called at two fixed steps. *Triage* picks the candidates worth reading in full.
  *Compose* reads the article text, rejects weak stories with a reason, and writes the summaries.
- **Code has the last word.** Both model answers must match a JSON schema with no field for a URL,
  a date or a source tier; those always come from the checked candidate. Model text that contains a
  link is dropped, and a press report needs an official original before it is accepted.

A run therefore costs two model requests, and every mechanical rule is covered by unit tests.

## Architecture

```
EventBridge Scheduler (07:00 Europe/Berlin)
        │ RunTask
        ▼
ECS Fargate task, arm64, eu-central-1 ──► Gemini API (triage, compose)
  public subnet, no inbound rule      ──► Amazon SES (DKIM-verified domain) ──► email
        │                             ──► S3 (run folder, "sent today" marker, sent-story history)
        │                             ──► Slack (run notice), Langfuse (trace)
        ├── SSM Parameter Store: API keys and recipient (SecureString)
        └── CloudWatch Logs; an EventBridge rule sends an SNS alert when the task fails
```

The job runs about two minutes a day, so it is a standalone Fargate task started by a schedule,
not a service or an always-on instance. The task only needs outbound access, so it runs in a public
subnet with a security group that allows no inbound traffic; a NAT gateway would cost more than the
task itself. All infrastructure is described in Terraform under `infra/`.

Inside the container, the pipeline talks to the outside world through ports, which keeps the core
testable without AWS:

| Port | Adapter on AWS | Adapter for local work |
|---|---|---|
| `llm.LLM` | Gemini API with structured output (Claude when its key is set) | same |
| `mail.Mailer` | `SesMailer` through the task role | `SmtpMailer` |
| run store | `S3RunStore` | the local run folder |
| notifier | `SlackNotifier` | none |
| observer | Langfuse | none, unless the keys are set |

## Implementation

```
feeds ─► date window ─► keyword score ─► merge duplicates ─► drop already sent ─► shortlist (≤80)
                                                                                        │
                                           model: TRIAGE ◄──────────────────────────────┘
                                                  │
        fetch pages ─► text, date, consent and paywall check, official original
                                                  │
                                           model: COMPOSE ─► selection and writing
                                                  │
        code rules (URLs, dates, tiers from code) ─► thumbnails ─► render ─► validate ─► deliver
```

- `src/brief/pipeline.py` runs the stages; each stage writes its result to the run folder, so a
  failed run can continue from the stage that broke.
- `src/brief/history.py` keeps a brief from repeating earlier ones. Every sent brief records its
  stories (canonical URLs, titles, which one led) in `history/<day>.json`, which later runs read
  back by key, so no database is needed. The date window starts at the last sent brief (24-72 h),
  and code drops any candidate whose URL was sent in the last 7 days. The same news under a new
  URL is a judgment call: both model steps see `recently_covered`, compose ranks the most
  significant new stories in `top_ranking`, and code never puts a covered story on top.
- `src/brief/prompts/` holds the two prompts and their JSON schemas.
- `src/brief/config/` holds the sources, the keyword topics and the domain tiers (Official, Press,
  Social) as data.
- `render_email.py` and `validate_email.py` render the email and refuse to send one that breaks
  the layout or content rules.
- Python 3.11 on Amazon Linux 2023, the same base image locally and on AWS.

## How it runs

Every day at 07:00 Europe/Berlin the scheduler starts the task with
`brief run --llm api --mail ses`:

1. The task reads its keys from Parameter Store and checks `s3://<bucket>/sent/<date>`. If today's
   brief was already sent, it stops with exit code 3, so a retry never sends a second email.
2. The pipeline collects, triages, reads and composes, then renders and validates the email.
3. SES sends the email, the sent marker and the story history are written, and the whole run
   folder is copied to S3.
4. Slack gets one message with the stories per tier, tokens and duration; Langfuse gets one trace
   with a span per stage and a generation per model call.

A run is stopped after 45 minutes. A failed run still copies its folder to S3, posts the failing
stage to Slack and triggers the failure alert. Exit codes: 0 done, 1 failed, 3 already sent,
11 the model API failed.

**CI/CD.** Every pull request runs actionlint, the unit tests with a 90% coverage gate, the prompt
injection checks and Playwright tests of the email layout. A merge to `main` repeats them, then
assumes an AWS role through GitHub OIDC (no stored AWS keys), builds the arm64 image, pushes it to
ECR and registers a new task definition revision. The next scheduled run uses it; rolling back means
reverting the pull request.

**Running it locally.** `bin/brief` runs everything in the same container image:

```bash
bin/brief build                                              # build the runtime and test images
bin/brief test                                               # unit tests with coverage
bin/brief run --llm api --dry-run                            # build and validate, send nothing
GEMINI_API_KEY=... bin/brief --to you@example.com run --llm api --mail smtp
```

The main settings are environment variables: `GEMINI_API_KEY` or `ANTHROPIC_API_KEY`, `BRIEF_TO`,
`BRIEF_MAIL_FROM`, `BRIEF_SMTP_*` for SMTP, `BRIEF_S3_BUCKET` for the S3 run store,
`SLACK_BOT_TOKEN` with `BRIEF_SLACK_CHANNEL`, and `LANGFUSE_PUBLIC_KEY` with `LANGFUSE_SECRET_KEY`.
Setting `BRIEF_SUBJECT_PREFIX` marks a test run: it ignores and never writes the sent marker.
`.env.example` lists them all, and `infra/README.md` covers the AWS setup.

## How I built this

I designed the project and reviewed it; most of the code was written by an AI coding agent working
from my specifications. I decided where rules end and the model starts, the two bounded model steps
and their contracts, and the AWS setup, and I verified the scheduled runs in AWS and Langfuse.
