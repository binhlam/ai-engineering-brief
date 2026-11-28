provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project   = "ai-engineering-brief"
      ManagedBy = "terraform"
    }
  }
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  name       = "ai-brief"

  # Built from names, not from resource attributes, so IAM policies do not depend on a
  # particular task definition revision.
  cluster_arn     = "arn:${local.partition}:ecs:${var.aws_region}:${local.account_id}:cluster/${local.name}"
  task_family_arn = "arn:${local.partition}:ecs:${var.aws_region}:${local.account_id}:task-definition/${local.name}"
  task_arn_prefix = "arn:${local.partition}:ecs:${var.aws_region}:${local.account_id}:task/${local.name}"
}
