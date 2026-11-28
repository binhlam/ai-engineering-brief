variable "aws_region" {
  description = "Region of every resource. The S3 backend region is fixed separately in backend.tf."
  type        = string
  default     = "eu-central-1"
}

variable "image_tag" {
  description = "Tag of the image in the ai-engineering-brief ECR repository that the task runs."
  type        = string
  default     = "latest"
}

variable "mail_from" {
  description = "Bare sender address (no display name). Must be inside mail_from_domain. The task role may send only from this address."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s<>]+@[^@\\s<>]+$", var.mail_from))
    error_message = "mail_from must be a bare address such as brief@example.com, without a display name."
  }

  validation {
    condition     = endswith(lower(var.mail_from), "@${lower(var.mail_from_domain)}")
    error_message = "mail_from must be an address in mail_from_domain, otherwise SES has no verified identity for it."
  }
}

variable "mail_from_domain" {
  description = "Domain verified in SES (DKIM) and used for sending."
  type        = string
  default     = "lbapps.dev"
}

variable "sandbox_recipient_identity" {
  description = "Optional recipient address to verify as its own SES identity while the account is in the SES sandbox. SES sends a confirmation link to it. Set in terraform.tfvars, never in the repo."
  type        = string
  default     = null
}

variable "route53_zone_id" {
  description = "Route 53 hosted zone id of mail_from_domain. When set, the three DKIM CNAME records are created; when null they are only output."
  type        = string
  default     = null
}

variable "subject_prefix" {
  description = "Value of BRIEF_SUBJECT_PREFIX for scheduled runs (for example \"[TEST] \")."
  type        = string
  default     = ""
}

variable "slack_channel" {
  description = "Value of BRIEF_SLACK_CHANNEL."
  type        = string
  default     = "agent-ai-brief-deploy"
}

variable "vpc_id" {
  description = "VPC of the task. null = the default VPC of the region (plan fails if there is none)."
  type        = string
  default     = null
}

variable "subnet_ids" {
  description = "Public subnets of the task (route to an internet gateway). null = every subnet of the VPC that assigns public IPs on launch."
  type        = list(string)
  default     = null

  validation {
    condition     = var.subnet_ids == null || var.vpc_id != null
    error_message = "When subnet_ids is set, set vpc_id to the VPC of those subnets as well."
  }
}

variable "schedule_enabled" {
  description = "false = the daily schedule exists but is DISABLED."
  type        = bool
  default     = false
}

variable "schedule_expression" {
  description = "EventBridge Scheduler expression, evaluated in schedule_timezone."
  type        = string
  default     = "cron(0 7 * * ? *)"
}

variable "schedule_timezone" {
  description = "IANA time zone of the schedule (DST-aware)."
  type        = string
  default     = "Europe/Berlin"
}

variable "task_cpu" {
  description = "Fargate CPU units."
  type        = number
  default     = 1024
}

variable "task_memory" {
  description = "Fargate memory in MiB."
  type        = number
  default     = 2048
}

variable "task_hard_timeout_seconds" {
  description = "Optional hard limit for one run. When set, the container entrypoint becomes `timeout -k 30 <n> brief`, so the run is killed and exits 124 (which raises the failure alarm). null = image entrypoint unchanged; ECS itself has no maximum task duration."
  type        = number
  default     = null
}

variable "ok_exit_codes" {
  description = "Exit codes of the container `brief` that do NOT raise the failure alarm."
  type        = list(number)
  default     = [0]
}

variable "create_github_oidc_provider" {
  description = "true = create the IAM OIDC provider token.actions.githubusercontent.com. false = it already exists in the account and is looked up."
  type        = bool
  default     = false
}

variable "github_repository" {
  description = "owner/name of the only GitHub repository that may assume the deploy role."
  type        = string
  default     = "binhlam/ai-engineering-brief"
}

variable "github_ref" {
  description = "The only git ref that may assume the deploy role."
  type        = string
  default     = "refs/heads/main"
}

variable "github_oidc_subject_prefix" {
  description = "Prefix of the OIDC subject claim GitHub issues for the repository. Repositories with immutable subjects use repo:<owner>@<owner id>/<repo>@<repo id>; read it with: gh api repos/<owner>/<repo>/actions/oidc/customization/sub. Null = repo:<github_repository>."
  type        = string
  default     = null
}
