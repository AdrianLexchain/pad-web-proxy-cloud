# Target architecture (Proiectul #3):
#   Internet -> proxy droplet (:80) -> N DW droplets (:8000, private network only)
#   DW droplets -> managed PostgreSQL;  proxy -> managed Valkey (Redis protocol)
# Everything lives in one VPC; the firewalls allow only the flows listed above.

locals {
  tags = ["${var.project}", "terraform"]
}

resource "digitalocean_vpc" "main" {
  name     = "${var.project}-vpc"
  region   = var.region
  ip_range = "10.20.0.0/16"
}

resource "digitalocean_tag" "dw" {
  name = "${var.project}-dw"
}

resource "digitalocean_tag" "proxy" {
  name = "${var.project}-proxy"
}

# ---------------------------------------------------------------- managed services

resource "digitalocean_database_cluster" "postgres" {
  name                 = "${var.project}-postgres"
  engine               = "pg"
  version              = "16"
  size                 = var.postgres_size
  region               = var.region
  node_count           = 1
  private_network_uuid = digitalocean_vpc.main.id
  tags                 = local.tags
}

resource "digitalocean_database_db" "warehouse" {
  cluster_id = digitalocean_database_cluster.postgres.id
  name       = "warehouse"
}

resource "digitalocean_database_user" "dw" {
  cluster_id = digitalocean_database_cluster.postgres.id
  name       = "dw"
}

# DigitalOcean replaced its managed Redis with Valkey, a Redis-protocol fork:
# the proxy talks to it with the same redis-py client.
resource "digitalocean_database_cluster" "cache" {
  name                 = "${var.project}-cache"
  engine               = "valkey"
  version              = "8"
  size                 = var.cache_size
  region               = var.region
  node_count           = 1
  private_network_uuid = digitalocean_vpc.main.id
  tags                 = local.tags
}

data "digitalocean_database_ca" "postgres" {
  cluster_id = digitalocean_database_cluster.postgres.id
}

data "digitalocean_database_ca" "cache" {
  cluster_id = digitalocean_database_cluster.cache.id
}

# Only the DW droplets may connect to PostgreSQL, only the proxy to the cache.
resource "digitalocean_database_firewall" "postgres" {
  cluster_id = digitalocean_database_cluster.postgres.id

  rule {
    type  = "tag"
    value = digitalocean_tag.dw.name
  }
}

resource "digitalocean_database_firewall" "cache" {
  cluster_id = digitalocean_database_cluster.cache.id

  rule {
    type  = "tag"
    value = digitalocean_tag.proxy.name
  }
}

locals {
  database_url = format(
    "postgresql://%s:%s@%s:%d/%s?sslmode=verify-ca&sslrootcert=/etc/pad/postgres-ca.crt",
    digitalocean_database_user.dw.name,
    urlencode(digitalocean_database_user.dw.password),
    digitalocean_database_cluster.postgres.private_host,
    digitalocean_database_cluster.postgres.port,
    digitalocean_database_db.warehouse.name,
  )

  redis_url = format(
    "rediss://%s:%s@%s:%d/0?ssl_ca_certs=/etc/pad/cache-ca.crt&ssl_check_hostname=false",
    digitalocean_database_cluster.cache.user,
    urlencode(digitalocean_database_cluster.cache.password),
    digitalocean_database_cluster.cache.private_host,
    digitalocean_database_cluster.cache.port,
  )
}

# ---------------------------------------------------------------- droplets

resource "digitalocean_droplet" "dw" {
  count      = var.dw_count
  name       = "${var.project}-dw${count.index + 1}"
  image      = var.droplet_image
  size       = var.dw_size
  region     = var.region
  vpc_uuid   = digitalocean_vpc.main.id
  ssh_keys   = var.ssh_key_fingerprints
  monitoring = true
  tags       = concat(local.tags, [digitalocean_tag.dw.name])

  user_data = templatefile("${path.module}/cloud-init/warehouse.yaml.tftpl", {
    node_id           = "dw${count.index + 1}"
    image             = "${var.image_repository}/warehouse:${var.image_tag}"
    database_url      = local.database_url
    postgres_ca       = data.digitalocean_database_ca.postgres.certificate
    registry_username = var.registry_username
    registry_token    = var.registry_token
  })

  lifecycle {
    # New image versions are rolled out by deploy/scripts/rolling-update.sh,
    # not by recreating the droplets.
    ignore_changes = [user_data, ssh_keys, image]
  }
}

resource "digitalocean_droplet" "proxy" {
  name       = "${var.project}-proxy"
  image      = var.droplet_image
  size       = var.proxy_size
  region     = var.region
  vpc_uuid   = digitalocean_vpc.main.id
  ssh_keys   = var.ssh_key_fingerprints
  monitoring = true
  tags       = concat(local.tags, [digitalocean_tag.proxy.name])

  user_data = templatefile("${path.module}/cloud-init/proxy.yaml.tftpl", {
    image             = "${var.image_repository}/proxy:${var.image_tag}"
    upstreams         = join(",", [for d in digitalocean_droplet.dw : "http://${d.ipv4_address_private}:8000"])
    redis_url         = local.redis_url
    cache_ca          = data.digitalocean_database_ca.cache.certificate
    cache_ttl_seconds = var.cache_ttl_seconds
    registry_username = var.registry_username
    registry_token    = var.registry_token
  })

  lifecycle {
    ignore_changes = [user_data, ssh_keys, image]
  }
}

# ---------------------------------------------------------------- firewalls

resource "digitalocean_firewall" "proxy" {
  name        = "${var.project}-proxy-fw"
  droplet_ids = [digitalocean_droplet.proxy.id]

  inbound_rule {
    protocol         = "tcp"
    port_range       = "80"
    source_addresses = ["0.0.0.0/0", "::/0"]
  }

  inbound_rule {
    protocol         = "tcp"
    port_range       = "22"
    source_addresses = var.admin_cidrs
  }

  outbound_rule {
    protocol              = "tcp"
    port_range            = "1-65535"
    destination_addresses = ["0.0.0.0/0", "::/0"]
  }

  outbound_rule {
    protocol              = "udp"
    port_range            = "1-65535"
    destination_addresses = ["0.0.0.0/0", "::/0"]
  }

  outbound_rule {
    protocol              = "icmp"
    destination_addresses = ["0.0.0.0/0", "::/0"]
  }
}

resource "digitalocean_firewall" "dw" {
  name        = "${var.project}-dw-fw"
  droplet_ids = digitalocean_droplet.dw[*].id

  # API traffic and SSH only from the proxy droplet (it is also the SSH bastion).
  inbound_rule {
    protocol    = "tcp"
    port_range  = "8000"
    source_tags = [digitalocean_tag.proxy.name]
  }

  inbound_rule {
    protocol    = "tcp"
    port_range  = "22"
    source_tags = [digitalocean_tag.proxy.name]
  }

  outbound_rule {
    protocol              = "tcp"
    port_range            = "1-65535"
    destination_addresses = ["0.0.0.0/0", "::/0"]
  }

  outbound_rule {
    protocol              = "udp"
    port_range            = "1-65535"
    destination_addresses = ["0.0.0.0/0", "::/0"]
  }

  outbound_rule {
    protocol              = "icmp"
    destination_addresses = ["0.0.0.0/0", "::/0"]
  }
}

resource "digitalocean_project" "main" {
  name        = "${var.project}-web-proxy"
  description = "PAD lab 3: web proxy migrated to DigitalOcean"
  purpose     = "Class project / Educational purposes"
  environment = "Development"

  resources = concat(
    [digitalocean_droplet.proxy.urn],
    digitalocean_droplet.dw[*].urn,
    [digitalocean_database_cluster.postgres.urn, digitalocean_database_cluster.cache.urn],
  )
}
