terraform {
  required_version = ">= 1.6"

  required_providers {
    digitalocean = {
      source  = "digitalocean/digitalocean"
      version = "~> 2.50"
    }
  }
}

# The API token is read from the DIGITALOCEAN_TOKEN environment variable,
# never from a file in the repository.
provider "digitalocean" {}
