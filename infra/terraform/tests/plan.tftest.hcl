# Offline plan/apply against a mocked AWS provider: no credentials, no AWS calls, nothing
# is created.
#   terraform init -backend=false && terraform test
mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "000000000000"
    }
  }
  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
  mock_data "aws_vpc" {
    defaults = {
      id = "vpc-00000000000000000"
    }
  }
  mock_data "aws_subnets" {
    defaults = {
      ids = ["subnet-00000000000000000", "subnet-11111111111111111"]
    }
  }
  mock_data "aws_iam_openid_connect_provider" {
    defaults = {
      arn = "arn:aws:iam::000000000000:oidc-provider/token.actions.githubusercontent.com"
    }
  }
  # Computed ARNs are validated by the resources that consume them, so they need a valid shape.
  mock_resource "aws_iam_role" {
    defaults = {
      arn = "arn:aws:iam::000000000000:role/mock"
    }
  }
  mock_resource "aws_sns_topic" {
    defaults = {
      arn = "arn:aws:sns:eu-central-1:000000000000:mock"
    }
  }
  mock_resource "aws_ecs_cluster" {
    defaults = {
      arn = "arn:aws:ecs:eu-central-1:000000000000:cluster/ai-brief"
    }
  }
  mock_resource "aws_ecs_task_definition" {
    defaults = {
      arn                  = "arn:aws:ecs:eu-central-1:000000000000:task-definition/ai-brief:1"
      arn_without_revision = "arn:aws:ecs:eu-central-1:000000000000:task-definition/ai-brief"
    }
  }
  mock_resource "aws_cloudwatch_event_rule" {
    defaults = {
      arn = "arn:aws:events:eu-central-1:000000000000:rule/mock"
    }
  }
  mock_resource "aws_ecr_repository" {
    defaults = {
      arn            = "arn:aws:ecr:eu-central-1:000000000000:repository/ai-engineering-brief"
      repository_url = "000000000000.dkr.ecr.eu-central-1.amazonaws.com/ai-engineering-brief"
    }
  }
  mock_resource "aws_ssm_parameter" {
    defaults = {
      arn = "arn:aws:ssm:eu-central-1:000000000000:parameter/ai-brief/MOCK"
    }
  }
  mock_resource "aws_s3_bucket" {
    defaults = {
      arn = "arn:aws:s3:::ai-brief-runs-000000000000"
    }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = {
      arn = "arn:aws:logs:eu-central-1:000000000000:log-group:/ai-brief"
    }
  }
  mock_resource "aws_sesv2_email_identity" {
    defaults = {
      arn = "arn:aws:ses:eu-central-1:000000000000:identity/example.com"
      dkim_signing_attributes = {
        tokens = ["token1", "token2", "token3"]
      }
    }
  }
}

variables {
  mail_from        = "brief@example.com"
  mail_from_domain = "example.com"
}

run "defaults" {
  command = apply

  assert {
    condition     = aws_scheduler_schedule.daily.state == "DISABLED"
    error_message = "The schedule must be disabled by default."
  }
  assert {
    condition     = aws_s3_bucket.runs.bucket == "ai-brief-runs-000000000000"
    error_message = "Unexpected runs bucket name."
  }
  assert {
    condition     = length(aws_route53_record.dkim) == 0 && length(aws_sesv2_email_identity.sandbox_recipient) == 0
    error_message = "Route 53 records and the sandbox identity must be opt-in."
  }
  assert {
    condition     = length(aws_iam_openid_connect_provider.github) == 0
    error_message = "The OIDC provider must be looked up, not created, by default."
  }
  assert {
    condition     = !can(jsondecode(aws_ecs_task_definition.brief.container_definitions)[0].entryPoint)
    error_message = "The image entrypoint must stay untouched without a hard timeout."
  }
}

run "all_options" {
  command = apply

  variables {
    schedule_enabled            = true
    create_github_oidc_provider = true
    sandbox_recipient_identity  = "recipient@example.com"
    route53_zone_id             = "Z0000000000000000000"
    vpc_id                      = "vpc-11111111111111111"
    subnet_ids                  = ["subnet-22222222222222222"]
    task_hard_timeout_seconds   = 1800
    ok_exit_codes               = [0, 3]
  }

  assert {
    condition     = aws_scheduler_schedule.daily.state == "ENABLED"
    error_message = "schedule_enabled must enable the schedule."
  }
  assert {
    condition     = length(aws_route53_record.dkim) == 3
    error_message = "Three DKIM records expected."
  }
  assert {
    condition     = output.subnet_ids == tolist(["subnet-22222222222222222"])
    error_message = "subnet_ids override ignored."
  }
  assert {
    condition     = jsondecode(aws_ecs_task_definition.brief.container_definitions)[0].entryPoint[3] == "1800"
    error_message = "Hard timeout not applied to the entrypoint."
  }
}

run "mail_from_outside_domain_is_rejected" {
  command = plan

  variables {
    mail_from = "brief@other.example"
  }

  expect_failures = [var.mail_from]
}

run "subnets_without_vpc_are_rejected" {
  command = plan

  variables {
    subnet_ids = ["subnet-22222222222222222"]
  }

  expect_failures = [var.subnet_ids]
}
