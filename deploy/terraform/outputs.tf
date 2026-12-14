output "proxy_public_ip" {
  description = "Public IPv4 of the proxy droplet"
  value       = digitalocean_droplet.proxy.ipv4_address
}

output "proxy_url" {
  description = "Entry point of the system"
  value       = "http://${digitalocean_droplet.proxy.ipv4_address}"
}

output "dw_private_ips" {
  description = "Private (VPC) addresses of the DW droplets"
  value       = digitalocean_droplet.dw[*].ipv4_address_private
}

output "postgres_private_host" {
  description = "Private host of the managed PostgreSQL cluster"
  value       = digitalocean_database_cluster.postgres.private_host
}

output "cache_private_host" {
  description = "Private host of the managed Valkey cluster"
  value       = digitalocean_database_cluster.cache.private_host
}

output "image_repository" {
  description = "Registry path the droplets pull from"
  value       = var.image_repository
}

output "ssh_to_dw_node" {
  description = "How to reach a DW node through the proxy (bastion)"
  value       = "ssh -J root@${digitalocean_droplet.proxy.ipv4_address} root@<dw private ip>"
}
