# AI Engineering Brief

A daily email of verified AI-engineering news. Code does the collecting and the checking; a
model does only what needs judgment: choosing what is worth reading and writing the summaries.

```
feeds (RSS/Atom, sitemap, HN, arXiv) ──► date window ─► keyword score ─► merge duplicates ─► shortlist (≤80)
                                                                                                 │
                                                       model: TRIAGE (titles + feed text) ◄──────┘
                                                                 │ ~20 ids
            fetch pages ─► text, date, consent/paywall check, official original of press reports
                                                                 │
                                    model: COMPOSE (article text) ─► verified selection + writing
                                                                 │
   code enforces rules (URLs/dates/tiers from code, press needs an official source) ─► thumbnails
                                                                 │
                         render (approved template) ─► validate (gate) ─► deliver (outbox | SMTP)
```

## Ports and adapters

| Port | Local (today) | Cloud (later) |
|---|---|---|
| `llm.LLM` | `HandoffLLM`: writes `runs/<date>/llm/<task>.request.md`; the Claude Code scheduled task answers it on the subscription | `AnthropicLLM`: one Claude API call per task with structured output (`--llm api`, needs `ANTHROPIC_API_KEY`) |
| `mail.Mailer` | `OutboxMailer`: writes `outbox/email.json` for the Gmail connector | `SmtpMailer`: Gmail app password or Amazon SES SMTP (`--mail smtp`) |

Prompts and JSON schemas live in `src/brief/prompts/` and are identical for both adapters.
Switching to the API means changing `--llm handoff` to `--llm api`; nothing else changes.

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
```

Exit codes of `run`: 0 finished, 10 model answer needed, 1 failed (validation or error), 3 already sent today.

Environment: `BRIEF_TO`, `BRIEF_HOME` (run folders, default `./runs`), `BRIEF_LLM`, `BRIEF_MAIL`,
`BRIEF_MODEL` (default `claude-opus-5-5`), `BRIEF_EFFORT` (default `low`), `ANTHROPIC_API_KEY`,
`BRIEF_SMTP_HOST`, `BRIEF_SMTP_PORT`, `BRIEF_SMTP_USER`, `BRIEF_SMTP_PASSWORD`, `BRIEF_MAIL_FROM`.

## Configuration

- `src/brief/config/sources.json`: feeds, publisher tier, score bonus, per-source date window.
- `src/brief/config/topics.json`: keyword topics and weights.
- `src/brief/config/tiers.json`: which domains count as Official / Press / Social.

`render_email.py` and `validate_email.py` are the approved email template and its gate, carried
over unchanged from the earlier agent-only version.
