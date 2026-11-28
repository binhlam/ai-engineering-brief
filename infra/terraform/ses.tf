resource "aws_sesv2_email_identity" "domain" {
  email_identity = var.mail_from_domain

  dkim_signing_attributes {
    next_signing_key_length = "RSA_2048_BIT"
  }
}

# Sandbox only: SES delivers to verified recipients only. Creating this identity makes SES send
# a confirmation link to the address; it stays "pending" until the link is clicked.
resource "aws_sesv2_email_identity" "sandbox_recipient" {
  count          = var.sandbox_recipient_identity != null ? 1 : 0
  email_identity = var.sandbox_recipient_identity
}

locals {
  dkim_tokens = aws_sesv2_email_identity.domain.dkim_signing_attributes[0].tokens

  # Easy DKIM always issues three tokens; indexed by position so the count is known at plan.
  dkim_records = [
    for i in range(3) : {
      name  = "${local.dkim_tokens[i]}._domainkey.${var.mail_from_domain}"
      type  = "CNAME"
      value = "${local.dkim_tokens[i]}.dkim.amazonses.com"
    }
  ]
}

resource "aws_route53_record" "dkim" {
  count = var.route53_zone_id != null ? 3 : 0

  zone_id = var.route53_zone_id
  name    = local.dkim_records[count.index].name
  type    = "CNAME"
  ttl     = 1800
  records = [local.dkim_records[count.index].value]
}
