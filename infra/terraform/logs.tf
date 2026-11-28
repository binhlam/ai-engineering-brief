resource "aws_cloudwatch_log_group" "brief" {
  name              = "/ai-brief"
  retention_in_days = 30
}
