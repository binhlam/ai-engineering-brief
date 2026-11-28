output "ecr_repository_url" {
  description = "Push the image here (tag = var.image_tag)."
  value       = aws_ecr_repository.brief.repository_url
}

output "cluster_name" {
  value = aws_ecs_cluster.brief.name
}

output "task_definition_family" {
  value = aws_ecs_task_definition.brief.family
}

output "task_definition_arn" {
  description = "ARN of the revision managed by Terraform."
  value       = aws_ecs_task_definition.brief.arn
}

output "subnet_ids" {
  value = local.subnet_ids
}

output "security_group_id" {
  value = aws_security_group.task.id
}

output "runs_bucket" {
  value = aws_s3_bucket.runs.bucket
}

output "log_group" {
  value = aws_cloudwatch_log_group.brief.name
}

output "task_execution_role_arn" {
  value = aws_iam_role.execution.arn
}

output "task_role_arn" {
  value = aws_iam_role.task.arn
}

output "github_deploy_role_arn" {
  description = "role-to-assume for aws-actions/configure-aws-credentials."
  value       = aws_iam_role.github_deploy.arn
}

output "alerts_topic_arn" {
  description = "SNS topic of the failure alarm. No subscription is created."
  value       = aws_sns_topic.alerts.arn
}

output "schedule_name" {
  value = aws_scheduler_schedule.daily.name
}

output "schedule_state" {
  value = aws_scheduler_schedule.daily.state
}

output "ses_dkim_records" {
  description = "The three CNAME records to create at the DNS provider of the mail domain (already created when route53_zone_id is set)."
  value       = local.dkim_records
}

output "run_task_command" {
  description = "Ready-to-paste manual run, with a subject prefix so a test mail is recognizable."
  value = join(" ", [
    "aws ecs run-task",
    "--region ${var.aws_region}",
    "--cluster ${aws_ecs_cluster.brief.name}",
    "--task-definition ${aws_ecs_task_definition.brief.family}",
    "--launch-type FARGATE",
    "--platform-version LATEST",
    "--count 1",
    "--network-configuration 'awsvpcConfiguration={subnets=[${join(",", local.subnet_ids)}],securityGroups=[${aws_security_group.task.id}],assignPublicIp=ENABLED}'",
    "--overrides '${jsonencode({
      containerOverrides = [{
        name        = local.container_name
        environment = [{ name = "BRIEF_SUBJECT_PREFIX", value = "[TEST] " }]
      }]
    })}'",
    "--query 'tasks[0].taskArn' --output text",
  ])
}
