resource "aws_sns_topic" "alerts" {
  name = "${local.name}-alerts"
}

# A task of this cluster stopped and either the container `brief` exited with a code that is
# not in var.ok_exit_codes (application failure, OOM kill = 137, hard timeout = 124), or the
# task never ran to its own end (image pull error, missing secret, platform termination).
resource "aws_cloudwatch_event_rule" "task_failed" {
  name        = "${local.name}-task-failed"
  description = "ai-brief task stopped with a failure"

  event_pattern = jsonencode({
    source      = ["aws.ecs"]
    detail-type = ["ECS Task State Change"]
    detail = {
      clusterArn = [aws_ecs_cluster.brief.arn]
      lastStatus = ["STOPPED"]
      "$or" = [
        {
          containers = {
            name     = [local.container_name]
            exitCode = [{ anything-but = var.ok_exit_codes }]
          }
        },
        {
          stopCode = [{ anything-but = ["EssentialContainerExited", "UserInitiated"] }]
        },
      ]
    }
  })
}

resource "aws_cloudwatch_event_target" "task_failed_sns" {
  rule      = aws_cloudwatch_event_rule.task_failed.name
  target_id = "sns"
  arn       = aws_sns_topic.alerts.arn
}

data "aws_iam_policy_document" "alerts_topic" {
  statement {
    sid       = "AllowFailureRuleToPublish"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]

    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_cloudwatch_event_rule.task_failed.arn]
    }
  }
}

resource "aws_sns_topic_policy" "alerts" {
  arn    = aws_sns_topic.alerts.arn
  policy = data.aws_iam_policy_document.alerts_topic.json
}
