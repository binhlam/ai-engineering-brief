# The task runs in public subnets with a public IP and no NAT gateway (see infra/README.md).
data "aws_vpc" "default" {
  count   = var.vpc_id == null ? 1 : 0
  default = true
}

locals {
  vpc_id = var.vpc_id != null ? var.vpc_id : data.aws_vpc.default[0].id
}

data "aws_subnets" "public" {
  count = var.subnet_ids == null ? 1 : 0

  filter {
    name   = "vpc-id"
    values = [local.vpc_id]
  }

  filter {
    name   = "map-public-ip-on-launch"
    values = ["true"]
  }
}

locals {
  subnet_ids = var.subnet_ids != null ? var.subnet_ids : sort(data.aws_subnets.public[0].ids)
}

resource "aws_security_group" "task" {
  name        = "${local.name}-task"
  description = "ai-brief Fargate task: no ingress, all egress"
  vpc_id      = local.vpc_id

  tags = {
    Name = "${local.name}-task"
  }

  lifecycle {
    precondition {
      condition     = length(local.subnet_ids) > 0
      error_message = "No public subnet found. Set vpc_id and subnet_ids explicitly."
    }
  }
}

# No ingress rule on purpose: nothing may connect to the task.
resource "aws_vpc_security_group_egress_rule" "all_ipv4" {
  security_group_id = aws_security_group.task.id
  description       = "All outbound (feeds, Gemini API, Slack, AWS APIs)"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "all_ipv6" {
  security_group_id = aws_security_group.task.id
  description       = "All outbound IPv6"
  ip_protocol       = "-1"
  cidr_ipv6         = "::/0"
}
