# Terraform only creates the parameters. Real values are written out of band
# (infra/README.md, "Set the secrets") and are ignored here, so they never appear in the repo
# or in a plan. Note: a refresh still reads the current value into the (encrypted, private)
# state file, marked sensitive.
locals {
  ssm_secret_names = toset(["ANTHROPIC_API_KEY", "GEMINI_API_KEY", "SLACK_BOT_TOKEN", "BRIEF_TO", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"])
}

resource "aws_ssm_parameter" "secret" {
  for_each = local.ssm_secret_names

  name        = "/ai-brief/${each.key}"
  description = "ai-engineering-brief: ${each.key} (value set out of band)"
  type        = "SecureString" # encrypted with the AWS managed key alias/aws/ssm
  value       = "placeholder-set-out-of-band"

  lifecycle {
    ignore_changes = [value]
  }
}
