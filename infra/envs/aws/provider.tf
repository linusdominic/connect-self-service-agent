provider "aws" {
  region = var.region

  # A plan or apply with credentials for any other account stops here.
  allowed_account_ids = [var.aws_account_id]

  default_tags {
    tags = {
      Project     = "connect-self-service-agent"
      Environment = var.environment
      ManagedBy   = "terraform"
      Owner       = var.owner
      Repository  = "connect-self-service-agent"
    }
  }
}
