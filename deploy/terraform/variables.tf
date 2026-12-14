variable "project" {
  description = "Prefix for every resource name"
  type        = string
  default     = "pad"
}

variable "region" {
  description = "DigitalOcean region (fra1 = Frankfurt, the closest to Chisinau)"
  type        = string
  default     = "fra1"
}

variable "dw_count" {
  description = "Number of data-warehouse droplets behind the proxy"
  type        = number
  default     = 3

  validation {
    condition     = var.dw_count >= 1 && var.dw_count <= 5
    error_message = "dw_count must be between 1 and 5."
  }
}

variable "droplet_image" {
  description = "Base image of the droplets (Docker is installed by cloud-init)"
  type        = string
  default     = "ubuntu-24-04-x64"
}

variable "dw_size" {
  description = "Droplet size of a DW node"
  type        = string
  default     = "s-1vcpu-1gb"
}

variable "proxy_size" {
  description = "Droplet size of the proxy"
  type        = string
  default     = "s-1vcpu-1gb"
}

variable "postgres_size" {
  description = "Size of the managed PostgreSQL cluster"
  type        = string
  default     = "db-s-1vcpu-1gb"
}

variable "cache_size" {
  description = "Size of the managed Valkey (Redis-compatible) cluster"
  type        = string
  default     = "db-s-1vcpu-1gb"
}

variable "ssh_key_fingerprints" {
  description = "Fingerprints of SSH keys already added to the DigitalOcean account"
  type        = list(string)
}

variable "admin_cidrs" {
  description = "Networks allowed to SSH into the proxy (bastion). Narrow it to your own IP; CI deployments need the runner to reach it."
  type        = list(string)
  default     = ["0.0.0.0/0", "::/0"]
}

variable "image_repository" {
  description = "Container registry path; images are <repository>/warehouse:<tag> and <repository>/proxy:<tag>"
  type        = string
  default     = "ghcr.io/adrianlexchain/pad-web-proxy-cloud"
}

variable "image_tag" {
  description = "Image tag used when a droplet is first created (later updates: deploy/scripts/rolling-update.sh)"
  type        = string
  default     = "latest"
}

variable "registry_username" {
  description = "Registry user, only needed if the images are private"
  type        = string
  default     = ""
}

variable "registry_token" {
  description = "Registry token (read:packages), only needed if the images are private"
  type        = string
  default     = ""
  sensitive   = true
}

variable "cache_ttl_seconds" {
  description = "TTL of cached GET responses in the proxy"
  type        = number
  default     = 30
}
