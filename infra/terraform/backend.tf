# Partial configuration: the bucket name contains the account id, so it is passed at init time:
#   terraform init -backend-config="bucket=ai-brief-tfstate-<account_id>"
# The bucket is created once by hand (see infra/README.md, "Bootstrap").
terraform {
  backend "s3" {
    key          = "ai-brief/terraform.tfstate"
    region       = "eu-central-1"
    encrypt      = true
    use_lockfile = true
  }
}
