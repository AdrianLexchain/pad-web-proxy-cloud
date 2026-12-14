# CI check: render both cloud-init templates with dummy values (no provider,
# no cloud account). The CI job parses the result as YAML.
terraform {
  required_version = ">= 1.6"
}

locals {
  dummy_ca = "-----BEGIN CERTIFICATE-----\nMIIDummy\n-----END CERTIFICATE-----\n"
}

output "warehouse" {
  value = templatefile("${path.module}/../cloud-init/warehouse.yaml.tftpl", {
    node_id           = "dw1"
    image             = "ghcr.io/example/pad/warehouse:test"
    database_url      = "postgresql://dw:p%40ss@private-db:25060/warehouse?sslmode=verify-ca&sslrootcert=/etc/pad/postgres-ca.crt"
    postgres_ca       = local.dummy_ca
    registry_username = "user"
    registry_token    = "token"
  })
}

output "proxy" {
  value = templatefile("${path.module}/../cloud-init/proxy.yaml.tftpl", {
    image             = "ghcr.io/example/pad/proxy:test"
    upstreams         = "http://10.20.0.2:8000,http://10.20.0.3:8000"
    redis_url         = "rediss://default:secret@private-cache:25061/0?ssl_ca_certs=/etc/pad/cache-ca.crt"
    cache_ca          = local.dummy_ca
    cache_ttl_seconds = 30
    registry_username = ""
    registry_token    = ""
  })
}
