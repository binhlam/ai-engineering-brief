# AI Engineering Brief

A daily email with the AI engineering news that matters for my work, built as a scheduled job on AWS.

A personal project by **Thai Binh Lam** · [Portfolio](https://portfolio.lbapps.dev/) ·
[Full write-up: design, AWS setup, CI/CD and measurements](https://portfolio.lbapps.dev/projects/building-my-ai-engineering-brief-part-1-a-scheduled-ecs-fargate-task-with-two-bounded-model-steps)

> [!NOTE]
> This project was developed with an AI coding agent. The architecture, the pipeline design and the
> rules that constrain the model were defined by the author, and all changes were reviewed and
> approved by the author before merging.

![The delivered brief in Gmail with the headline and the top story](https://cdn.lbapps.dev/images/d14c1326560952d1617dd9ee964893f8fbfe63c7391a3dd25462f319653b57a1.png)

## Why I built it

I follow coding agents, new models, agent frameworks and data engineering. The useful news is spread
over dozens of blogs, release pages and forums, and reading them by hand takes too long. I wanted one
short email each morning, but only with stories I can trust: each one must come from a real source,
carry a real publication date, and make a claim that the linked article actually states.

A language model alone is a poor fit for this, because it can invent a link or a date and a sentence
hidden in an article can steer it. So code does everything a rule can decide, and a model is called
only at two fixed steps where reading is required.

## Main components

![AWS architecture: EventBridge Scheduler starts an ECS Fargate task that uses Parameter Store, SES, S3, CloudWatch Logs, Slack and Langfuse](https://cdn.lbapps.dev/images/e04157dd83edb6a65bb2cd0c691ee8b02079f62f513f8ed45294480034d69572.png)

| Component | What it does | Where |
|---|---|---|
| Collection and checks | Reads 38 sources (RSS/Atom, a sitemap, Hacker News, arXiv), applies the date window, scores, merges duplicates, drops stories an earlier brief already sent, then fetches and checks the pages | `src/brief/feeds.py`, `pages.py`, `history.py` |
| Two model steps | *Triage* picks the candidates worth reading; *compose* reads the article text, rejects weak stories and writes the summaries. Both answers must match a JSON schema with no field for a URL, a date or a source tier | `src/brief/prompts/`, `src/brief/llm/` |
| Code rules | URLs, dates and tiers always come from the checked candidate; model text with a link is dropped; a press report needs an official original | `src/brief/assemble.py` |
| Email | Renders the email and refuses to send one that breaks the layout or content rules | `render_email.py`, `validate_email.py` |
| AWS run | EventBridge Scheduler starts an ECS Fargate task (arm64) at 07:00 Europe/Berlin; SES sends the email, S3 keeps the run folder and the history, Slack and Langfuse record the run. All of it is Terraform | `infra/` |
| CI/CD | Every pull request runs actionlint, unit tests with a 90% coverage gate, prompt injection checks and Playwright tests of the email layout; a merge to `main` builds the image and deploys through GitHub OIDC | `.github/workflows/` |

## Results

- The brief is sent every morning by the scheduled Fargate task; nothing runs between two briefs.
- Measured on 2026-12-03 in a test run of the task on AWS, started by hand with the image and task
  definition the schedule uses: the container ran for 1 minute 20 seconds and sent 8 stories.
  `claude-opus-5-5` answered both model steps. 24 pages were read in full; the model step rejected
  12 stories and the code rules dropped 2.
- A run costs two model requests. In that run they used 75,254 input and 4,493 output tokens
  (triage 23,066 and 1,154, compose 52,188 and 3,339), without prompt caching or batch requests. At
  the list price of Claude Opus 5.5 on that day, $4 per million input tokens and $20 per million
  output tokens, this is $0.30 + $0.09 = about $0.39. The Fargate task itself is estimated at well
  under one euro a month.
- The write-up reports an earlier measurement, so its figures for run time and cost differ from
  these.
- A model that obeys an instruction hidden in an article still cannot put a link into the email;
  this is covered by a test with an injection fixture.

## More detail

The [write-up on my portfolio](https://portfolio.lbapps.dev/projects/building-my-ai-engineering-brief-part-1-a-scheduled-ecs-fargate-task-with-two-bounded-model-steps)
explains the design decisions, the AWS architecture, the CI/CD pipeline, the Langfuse traces and the
cost comparison. In this repository, `.env.example` lists the settings and `infra/README.md` covers
the AWS setup. `bin/brief build`, `bin/brief test` and `bin/brief run --llm api --dry-run` run
everything locally in the same container image as on AWS. `CLAUDE.md` holds the rules for changes,
`docs/process/` how a task goes from a request to a merged pull request, `docs/runbook.md` the
commands to check, release and roll back, and `scripts/check.sh` runs the CI checks on a local
machine.

## License

[MIT](LICENSE)
