# Proiectul #3: aplicația în nori (DigitalOcean)

> **Stare:** infrastructura este descrisă integral ca cod și verificată automat în CI (`terraform fmt`, `terraform validate`, randarea și parsarea fișierelor cloud-init), dar **nu a fost provizionată**: nu a fost folosit niciun cont cloud și nu rulează nimic în DigitalOcean. Comenzile de mai jos sunt cele care ar face desfășurarea.

![Arhitectura cloud](../img/cloud-architecture.svg)

```mermaid
flowchart LR
    subgraph GH[GitHub]
      PUSH[push main] --> CI[CI: ruff, pytest, terraform validate, compose e2e]
      CI -->|doar dacă a trecut| CD[CD: imagini GHCR, terraform apply, rolling update]
    end
    CD --> GHCR[(GHCR images)]
    U[Clienți] -->|HTTP :80| P
    subgraph DO[DigitalOcean fra1]
      subgraph VPC[VPC 10.20.0.0/16]
        P[Droplet pad-proxy<br/>container proxy]
        D1[Droplet pad-dw1<br/>container warehouse]
        D2[Droplet pad-dw2<br/>container warehouse]
        D3[Droplet pad-dw3<br/>container warehouse]
      end
      PG[(Managed PostgreSQL 16)]
      VK[(Managed Valkey 8)]
    end
    P --> D1 & D2 & D3
    D1 & D2 & D3 --> PG
    P --> VK
    GHCR -. docker pull .-> P & D1 & D2 & D3
```

## Corespondența cu sarcinile

| Sarcină | Realizare în repository |
|---|---|
| Opțiunea 2: instanțe virtuale, aplicații copiate, reverse proxy, diagramă | `deploy/terraform/main.tf` (4 droplet-uri), `cloud-init/*.yaml.tftpl` (pornesc containerele), proxy-ul propriu din Proiectul #2, diagrama de mai sus |
| CI/CD | `.github/workflows/ci.yml` (build + teste la fiecare push pe `main`), `.github/workflows/cd.yml` (deploy doar după CI reușit) |
| Containere | `warehouse/Dockerfile`, `proxy/Dockerfile`, imagini publicate în GHCR, rulate cu Docker pe droplet-uri |
| Serviciu cloud gestionat | PostgreSQL gestionat (în locul containerului postgres) și Valkey gestionat (în locul containerului redis) |
| Infrastructure as Code | Terraform (`deploy/terraform`) + configurare automată a VM-urilor cu cloud-init |

## Resursele create de Terraform

| Resursă | Tip | Rol |
|---|---|---|
| `digitalocean_vpc.main` | rețea | rețea privată 10.20.0.0/16 |
| `digitalocean_droplet.proxy` | IaaS, s-1vcpu-1gb | reverse proxy, port public 80, bastion SSH |
| `digitalocean_droplet.dw[0..2]` | IaaS, s-1vcpu-1gb | nodurile DW, doar IP privat accesibil |
| `digitalocean_database_cluster.postgres` | DBaaS | PostgreSQL 16, baza `warehouse`, utilizatorul `dw` |
| `digitalocean_database_cluster.cache` | DBaaS | Valkey 8 (protocol Redis) pentru cache |
| `digitalocean_firewall.proxy/dw` | rețea | 80 public; 8000 și 22 pe DW doar de la proxy |
| `digitalocean_database_firewall.*` | rețea | PostgreSQL doar pentru `pad-dw`, cache doar pentru `pad-proxy` |
| `digitalocean_project.main` | organizare | grupează resursele |

Ieșiri: `proxy_url`, `proxy_public_ip`, `dw_private_ips`, `postgres_private_host`, `cache_private_host`.

## Procedura de desfășurare (manual)

Precondiții: cont DigitalOcean (credit din GitHub Student Developer Pack), un token API, o cheie SSH adăugată în cont, Terraform ≥ 1.6, `jq`.

```bash
# 1. imaginile (CD le publică automat; manual:)
echo "$GHCR_TOKEN" | docker login ghcr.io -u <utilizator> --password-stdin
docker build -f warehouse/Dockerfile -t ghcr.io/adrianlexchain/pad-web-proxy-cloud/warehouse:v1 .
docker build -f proxy/Dockerfile     -t ghcr.io/adrianlexchain/pad-web-proxy-cloud/proxy:v1 .
docker push ghcr.io/adrianlexchain/pad-web-proxy-cloud/warehouse:v1
docker push ghcr.io/adrianlexchain/pad-web-proxy-cloud/proxy:v1

# 2. infrastructura
cd deploy/terraform
export DIGITALOCEAN_TOKEN=dop_v1_...          # niciodată în fișiere din repository
cp terraform.tfvars.example terraform.tfvars   # amprenta cheii SSH, IP-ul vostru
terraform init
terraform plan -var image_tag=v1
terraform apply -var image_tag=v1              # ~5-10 min (clusterele gestionate durează cel mai mult)

# 3. verificare
curl "$(terraform output -raw proxy_url)/health/ready"
python -m scripts.seed --url "$(terraform output -raw proxy_url)" --count 200
python -m scripts.loadtest --url "$(terraform output -raw proxy_url)" --duration 30

# 4. versiune nouă, nod cu nod
deploy/scripts/rolling-update.sh v2

# 5. ștergere completă (opresc costurile)
terraform destroy
```

## Procedura automată (CD)

Workflow-ul `CD` pornește după fiecare rulare reușită a `CI` pe `main`. Pentru a-l activa se setează în GitHub (Settings → Secrets and variables → Actions):

| Nume | Tip | Conținut |
|---|---|---|
| `CD_ENABLED` | variabilă | `true` |
| `DIGITALOCEAN_TOKEN` | secret | token API DigitalOcean |
| `DEPLOY_SSH_KEY` | secret | cheia privată SSH acceptată de droplet-uri |
| `TF_SSH_KEY_FINGERPRINTS` | secret | `["aa:bb:..."]` |
| `TF_STATE_BUCKET`, `SPACES_ACCESS_KEY_ID`, `SPACES_SECRET_ACCESS_KEY` | secrete | bucket DigitalOcean Spaces pentru starea Terraform |

Fără ele, jobul `gate` afișează „CD is disabled” și nu construiește și nu desfășoară nimic.

Pașii CD: `gate` (CI reușit + configurare prezentă) → `images` (build + push în GHCR cu tag-ul = SHA-ul commit-ului) → `deploy` (`terraform plan/apply` cu starea în Spaces, `rolling-update.sh <sha>`, test de fum prin proxy).

## Cost estimativ (prețuri publice DigitalOcean, verificați înainte de apply)

4 droplet-uri de 1 GB și două clustere gestionate de 1 GB au un cost de ordinul zecilor de USD pe lună, acoperit de creditul din GitHub Student Developer Pack; `terraform destroy` oprește facturarea.

## Limite

- Proxy-ul este o singură instanță (pentru disponibilitate mare: două proxy-uri în spatele unui Load Balancer gestionat).
- Secretele de conexiune ajung în `user_data` (metadatele droplet-ului).
- `admin_cidrs` are implicit `0.0.0.0/0` pentru SSH pe proxy (necesar pentru runner-ele CI cu IP variabil; autentificare doar cu cheie). Pentru deploy manual se restrânge la IP-ul propriu.
- Nu există TLS public (HTTPS) pe proxy; s-ar adăuga un certificat Let's Encrypt sau un Load Balancer cu certificat gestionat.
