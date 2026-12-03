# Infrastructure: scheduled ECS Fargate task

Terraform for running the brief once a day in AWS (account `bl-dev`, region `eu-central-1`).
Everything it creates is new and separately named (`ai-brief*`, `ai-engineering-brief`,
`/ai-brief`); it does not read or change `n8n-cluster`, `portfolio-lb`, `portfolio-app` or
anything else in the account. The only shared things it looks up are the VPC/subnets and,
optionally, the existing GitHub OIDC provider.

```
EventBridge Scheduler  ai-brief-daily  (07:00 Europe/Berlin, DISABLED until you enable it)
        │ ecs:RunTask (role ai-brief-scheduler)
        ▼
ECS cluster ai-brief ─ Fargate task ai-brief (arm64, 1 vCPU / 2 GB), container `brief`
        │   image   ECR ai-engineering-brief:<image_tag>
        │   secrets SSM /ai-brief/{ANTHROPIC_API_KEY,SLACK_BOT_TOKEN,BRIEF_TO,LANGFUSE_PUBLIC_KEY,LANGFUSE_SECRET_KEY}
        │   logs    CloudWatch /ai-brief
        ├─► S3 ai-brief-runs-<account_id>   (runs/ 30 days, sent/ 90 days)
        └─► SES (from var.mail_from only)
task STOPPED with a failure ─► EventBridge rule ai-brief-task-failed ─► SNS ai-brief-alerts
GitHub Actions (main) ─► OIDC ─► role ai-brief-github-deploy ─► push image, run task
```

## Design notes

**Public subnets, no NAT gateway.** The task needs outbound internet (feeds, Claude API, Slack,
ECR, SSM, SES). A NAT gateway costs roughly 35 USD a month plus traffic, which is far more than
the task itself, so the task runs in public subnets with `assign_public_ip = true`. Its
security group has **no ingress rule** and allows all egress, so the public IP cannot be
connected to; it exists only for the few minutes a run takes. By default the default VPC and
all of its subnets that assign public IPs are used; override with `vpc_id` and `subnet_ids`
(the subnets must route to an internet gateway, otherwise the image pull fails).

**Run-time limit.** ECS has no maximum task duration. `stopTimeout = 120` in the task
definition is only the grace period between SIGTERM and SIGKILL when a task is stopped. The
hard limit of a run must come from the application or its entrypoint. Terraform offers
`task_hard_timeout_seconds`: when set, the container entrypoint becomes
`timeout -k 30 <n> brief` (GNU `timeout` is in the image), a run that takes too long exits
with 124 and raises the failure alarm. It is unset by default, so the image entrypoint is
used unchanged.

**Retries.** The schedule retries a failed `RunTask` call once (throttling, no capacity). A
task that started and then failed is not started again; the failure alarm reports it.

**Failure alarm.** The rule matches a stopped task of cluster `ai-brief` when the container
`brief` exited with a code outside `ok_exit_codes` (default `[0]`), or when the stop code is
anything other than a normal container exit or a manual stop (for example
`TaskFailedToStart`: image missing, secret missing, no route to ECR). The topic
`ai-brief-alerts` has no subscription; add one yourself, for example
`aws sns subscribe --topic-arn <alerts_topic_arn> --protocol email --notification-endpoint <address>`.
Note that `brief run` exits 3 for "already sent today"; with the default this raises the
alarm. Set `ok_exit_codes = [0, 3]` if a second run on one day should stay silent.

**Secrets.** Terraform creates the five SSM parameters with a placeholder and ignores later
changes of the value, so real values are never in the repo or in a plan. One caveat: when
Terraform refreshes, the provider reads the current value into the state file (marked
sensitive). The state bucket is private, encrypted and versioned; treat read access to it as
access to the secrets.

**Image tag.** The task definition points at `<ecr>:latest` (`image_tag`). Fargate resolves
the tag at every task start, so pushing a new `latest` is enough for the next run. The
schedule targets the task definition family without a revision, so a revision registered by
the pipeline is used as well. If the pipeline registers revisions, the next
`terraform apply` that changes the task definition creates a newer revision that wins again.

## Prerequisites

- Docker. Terraform is never installed on the host; it runs from the pinned image.
- AWS CLI v2 with a profile for the account. Examples assume `AWS_PROFILE=bl-dev`.
- Verified versions: Terraform **1.17.2** (`hashicorp/terraform:1.17.2`), AWS provider
  **6.74.0** (constraint `~> 6.0`, pinned in `terraform/.terraform.lock.hcl`; commit that file).

All commands run from `infra/terraform`:

```bash
cd infra/terraform
export AWS_PROFILE=bl-dev
ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"

tf() {
  docker run --rm -it \
    -v "$PWD":/w -w /w \
    -v "$HOME/.aws":/root/.aws:ro \
    -e AWS_PROFILE \
    hashicorp/terraform:1.17.2 "$@"
}
```

`~/.aws` is mounted read-only. With IAM Identity Center (SSO), run `aws sso login` on the host
first; the container only reads the cached token. If your credentials are environment
variables instead, pass `-e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN`
and drop the mount.

## 1. Bootstrap the state bucket (once per account)

The state bucket cannot be created by the configuration that stores its state in it.

```bash
BUCKET="ai-brief-tfstate-${ACCOUNT_ID}"

aws s3api create-bucket --bucket "$BUCKET" --region eu-central-1 \
  --create-bucket-configuration LocationConstraint=eu-central-1

aws s3api put-bucket-versioning --bucket "$BUCKET" \
  --versioning-configuration Status=Enabled

aws s3api put-public-access-block --bucket "$BUCKET" \
  --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
```

New buckets are encrypted with SSE-S3 by default. State locking uses a lock object in the same
bucket (`use_lockfile = true`), so no DynamoDB table is needed.

## 2. Configure, init, plan, apply

```bash
cp terraform.tfvars.example terraform.tfvars     # ignored by git; set mail_from at least

tf init -backend-config="bucket=ai-brief-tfstate-${ACCOUNT_ID}"
tf plan -out=tfplan
tf apply tfplan
```

Check before the first plan:

| Question | How to check | Variable |
|---|---|---|
| Does the GitHub OIDC provider exist already? | `aws iam list-open-id-connect-providers` shows `token.actions.githubusercontent.com` | exists: leave `create_github_oidc_provider = false`; missing: set `true` |
| Is there a default VPC with public subnets? | `aws ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[].VpcId'` | none: set `vpc_id` and `subnet_ids` |
| Is the mail domain hosted in Route 53 here? | `aws route53 list-hosted-zones-by-name --dns-name <domain>` | yes: set `route53_zone_id`; no: create the records from output `ses_dkim_records` at the DNS provider |
| Is SES still in the sandbox? | `aws sesv2 get-account --query ProductionAccessEnabled` | `false`: set `sandbox_recipient_identity` and click the link SES mails to that address |

Local checks that need no credentials:

```bash
tf fmt -check -recursive
tf init -backend=false && tf validate
tf test                      # mocked provider, nothing is created (tests/plan.tftest.hcl)
```

`init -backend=false` and the real `init` use the same `.terraform` folder; after the offline
checks run the real `tf init -backend-config=...` again before `plan`.

## 3. Set the secrets (out of band)

The values are typed into a hidden prompt and reach the CLI through stdin, so they are neither
echoed, nor stored in the shell history, nor visible in the process list.

```bash
put_secret() {            # usage: put_secret ANTHROPIC_API_KEY
  local value
  read -rs "value?Value for /ai-brief/$1: "      # zsh; in bash: read -rsp "Value: " value
  echo
  printf '%s' "$value" | aws ssm put-parameter --region eu-central-1 \
    --name "/ai-brief/$1" --type SecureString --overwrite \
    --value file:///dev/stdin --query Version --output text
  unset value
}

put_secret ANTHROPIC_API_KEY
put_secret SLACK_BOT_TOKEN
put_secret BRIEF_TO          # recipient address
```

Check that a value was written without printing it:

```bash
aws ssm describe-parameters --region eu-central-1 \
  --parameter-filters Key=Name,Option=BeginsWith,Values=/ai-brief/ \
  --query 'Parameters[].[Name,Version,LastModifiedDate]' --output table
```

Version 1 is the placeholder; a real value has version 2 or higher. A task started while a
placeholder is still in place starts normally and then fails inside the application.

## 4. Mail (SES)

1. DKIM: create the three CNAME records of `tf output ses_dkim_records` (skipped when
   `route53_zone_id` is set, Terraform creates them). Verification usually takes minutes and can
   take up to 72 hours: `aws sesv2 get-email-identity --email-identity <domain> --query DkimAttributes.Status`
   must return `SUCCESS`.
2. Sandbox: a new SES account can only send to verified addresses. Set
   `sandbox_recipient_identity`, apply, and click the confirmation link. For unrestricted
   sending request production access in the SES console; Terraform does not do that.
3. The task role may send only with `From` equal to `mail_from`.

## 5. Push an image and do a manual test run

```bash
REPO="$(tf output -raw ecr_repository_url)"
aws ecr get-login-password --region eu-central-1 | docker login --username AWS --password-stdin "${REPO%%/*}"
docker build --platform linux/arm64 --target runtime -t "$REPO:latest" ../..
docker push "$REPO:latest"

tf output -raw run_task_command      # prints the full `aws ecs run-task ...` command
```

Paste the printed command. It starts one task with `BRIEF_SUBJECT_PREFIX="[TEST] "` as a
container override and prints the task ARN. Then:

```bash
aws ecs wait tasks-stopped --region eu-central-1 --cluster ai-brief --tasks <task-arn>
aws ecs describe-tasks --region eu-central-1 --cluster ai-brief --tasks <task-arn> \
  --query 'tasks[0].{stopCode:stopCode,reason:stoppedReason,exit:containers[0].exitCode}'
aws logs tail /ai-brief --region eu-central-1 --since 30m
```

`exit: 0` and a mail in the inbox mean the run worked. `exit: null` with
`stopCode: TaskFailedToStart` means the container never started; `reason` says why.

## 6. Enable the schedule

Only after a successful manual run:

```bash
# terraform.tfvars
schedule_enabled = true
```

```bash
tf plan -out=tfplan && tf apply tfplan
aws scheduler get-schedule --region eu-central-1 --name ai-brief-daily --query State
```

To pause, set it back to `false` and apply. Changing the state in the console instead works
until the next apply, which restores the value of the variable.

## 7. Destroy

```bash
tf plan -destroy -out=tfplan && tf apply tfplan
```

Two resources refuse to be deleted while they hold data, on purpose:

- the runs bucket, if it has objects: `aws s3 rm "s3://ai-brief-runs-${ACCOUNT_ID}" --recursive`
- the ECR repository, if it has images:
  `aws ecr delete-repository --region eu-central-1 --repository-name ai-engineering-brief --force`

Run those, then destroy again. With `create_github_oidc_provider = true` the destroy also
removes the OIDC provider; if another repository started using it in the meantime, remove it
from the state first (`tf state rm 'aws_iam_openid_connect_provider.github[0]'`). The state
bucket is not managed here; delete it by hand (all versions) only when nothing else uses it.

## Files

| File | Content |
|---|---|
| `versions.tf`, `backend.tf`, `providers.tf` | Terraform/provider versions, S3 backend (partial), provider with default tags |
| `variables.tf`, `terraform.tfvars.example` | Inputs |
| `network.tf` | VPC/subnet lookup, security group (no ingress) |
| `ecr.tf`, `s3.tf`, `logs.tf`, `ssm.tf` | Image repository, runs bucket, log group, secret parameters |
| `iam.tf` | Task execution role and task role |
| `ecs.tf` | Cluster and task definition |
| `scheduler.tf` | Daily schedule and its role |
| `alerts.tf` | Failure rule and SNS topic |
| `ses.tf` | Domain identity, DKIM, optional sandbox recipient, optional Route 53 records |
| `github_oidc.tf` | OIDC provider (created or looked up) and the deploy role |
| `outputs.tf` | Outputs, including `run_task_command` |
| `tests/plan.tftest.hcl` | Offline tests of the variable logic with a mocked provider |

## The model key and the model order

The model steps call the Claude API with `/ai-brief/ANTHROPIC_API_KEY`. A parameter still holding
its placeholder (or the word `UNSET`) counts as not set, and the run then stops with a clear error.

- Set or rotate the key: `put_secret ANTHROPIC_API_KEY` (section 3), which asks for the value. The
  next task start reads it; no image build, no Terraform apply and no task definition change is
  involved. No script that copies a key from a file is kept in this repository.
- Models are tried in order (`BRIEF_MODELS`, default `claude-opus-5-5,claude-sonnet-5-5,claude-haiku-5-5`);
  the next one is used when a model is rate-limited, overloaded or unavailable. The run report and
  the Slack notice name the model that answered.
- One request may take at most 240 seconds and the SDK's own retries are off, so the model list is
  the only retry policy and three unreachable models still fit into the run's time limit.
- The image has no other provider, so a run without a real key stops at setup (Slack notice, no
  email).
- The Gemini adapter and its `/ai-brief/GEMINI_API_KEY` parameter are gone: the `terraform apply`
  after the change to Claude deleted the parameter and dropped it from the task definition, which
  now names the five secrets shown in the diagram at the top. A task definition revision registered
  before that apply still names the deleted parameter and cannot start.
- Run a `terraform apply` that changes the task definition at a time when no deployment is running:
  a deployment copies the latest task definition, and one that overlaps the apply could register a
  revision with the content from before the apply.

