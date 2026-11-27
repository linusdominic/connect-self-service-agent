terraform {
  required_version = "~> 1.17"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74"
    }
  }

  # Remote state. Create the bucket out of band (versioned, SSE-KMS, public access
  # blocked), fill in the three values and `terraform init`. use_lockfile keeps the
  # lock next to the state object with S3 conditional writes, so no lock table is needed.
  #
  # backend "s3" {
  #   bucket       = "<org>-terraform-state-<account-id>"
  #   key          = "connect-self-service-agent/<environment>/terraform.tfstate"
  #   region       = "us-east-1"
  #   encrypt      = true
  #   use_lockfile = true
  # }
}
