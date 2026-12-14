# PAD: Web proxy (cache, load balancing, reziliență) și livrare în cloud

Proiect pentru disciplina **Programarea aplicațiilor distribuite** (UTM, FCIM).
Autor: Manole Adrian, grupa SI-231.

| Etapă | Tag | Conținut |
|---|---|---|
| Proiectul #2 – Web proxy | `lab2-v1.0` | noduri data-warehouse concurente, reverse proxy cu cache Redis, round-robin, circuit breaker |
| Proiectul #3 – Aplicație în nori | `lab3-v1.0` | Dockerfile, CI/CD GitHub Actions, Terraform DigitalOcean, cloud-init |

## Ce face sistemul

- **Nodul DW** (`warehouse/`) păstrează angajații și răspunde prin HTTP: `GET` pentru clienți, `PUT` pentru nodurile de stocare, `POST` pentru modificări, `GET /v1/updates/employees` pentru metoda pull. Procesează cererile concurent (`ThreadingHTTPServer`, un fir per conexiune), iar maparea cererilor pe operații se face în `controller.py`. Clientul alege formatul: JSON sau XML (`Accept` sau `?format=`).
- **Reverse proxy-ul** (`proxy/`) primește toate cererile: păstrează conexiunile (keep-alive spre clienți și pool spre DW), servește citirile din cache-ul Redis, distribuie cererile round-robin pe nodurile sănătoase și protejează sistemul cu timeout, retry pentru GET, circuit breaker și limitarea concurenței.
- Toate nodurile DW folosesc aceeași bază PostgreSQL, deci nu își sincronizează datele.

![Arhitectura](docs/img/architecture.svg)

## Pornire rapidă

```bash
cp .env.example .env                    # setați POSTGRES_PASSWORD
docker compose up -d --build --wait     # postgres, redis, dw1-dw3, proxy
python -m scripts.seed --url http://localhost:8080 --count 200
curl -s "localhost:8080/v1/employees?limit=3"
curl -s -H "Accept: application/xml" "localhost:8080/v1/employee?id=1"
```

## API (contract complet: [`contracts/openapi-v1.yaml`](contracts/openapi-v1.yaml))

| Metodă și cale | Cine o folosește | Descriere |
|---|---|---|
| `GET /v1/employees?offset=0&limit=20` | client | pagină de angajați (cache în proxy) |
| `GET /v1/employee?id=1` | client | un angajat (cache în proxy) |
| `PUT /v1/employee` | nod de stocare | creează sau înlocuiește; idempotent (`X-Write-Outcome`) |
| `POST /v1/updates/employees` | client / nod sursă | modificare parțială, cere `Idempotency-Key` |
| `GET /v1/updates/employees?since=N` | nod sursă (pull) | mesajele `EmployeeUpdated` după cursorul `N` |
| `GET /health/live`, `/health/ready` | orchestrator | viu / pregătit (dependențe verificate) |
| `GET /_proxy/status` | operator | noduri, circuite, statistici cache |

Erorile au un singur format (`contracts/schemas/error-v1.schema.json`) cu `code`, `message`, `correlationId` și `retryable`.

## Teste

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
ruff check . && pytest                                  # unit + contract
PAD_TEST_DATABASE_URL=... PAD_TEST_REDIS_URL=... pytest tests/infra   # PostgreSQL și Redis reale
PAD_PROXY_URL=http://localhost:8080 pytest -m integration            # stiva docker compose
```

| Director | Ce verifică |
|---|---|
| `tests/unit` | negocierea JSON/XML, validare, repository thread-safe, server HTTP (concurență, keep-alive, limitare), cache (TTL, invalidare, fail-open), round-robin, circuit breaker, backoff, proxy cu noduri false (retry, timeout, 503/504, correlationId) |
| `tests/contract` | răspunsurile reale respectă OpenAPI v1; rutele implementate = rutele documentate; câmpurile v1 nu au fost șterse |
| `tests/infra` | PostgreSQL: idempotență sub 20 de fire paralele; Redis: TTL și invalidare |
| `tests/integration` | stiva completă prin proxy |

## Documentație

| Livrabil | Fișier |
|---|---|
| Diagrama | [`docs/architecture.md`](docs/architecture.md) (Mermaid + SVG) |
| ADR | [`docs/adr/ADR-001-dw-concurrency-and-storage.md`](docs/adr/ADR-001-dw-concurrency-and-storage.md), [`docs/adr/ADR-002-proxy-cache-and-resilience.md`](docs/adr/ADR-002-proxy-cache-and-resilience.md) |
| Scenariul de eșec și măsurători p50/p95/p99 | [`docs/failure-scenario.md`](docs/failure-scenario.md), date brute în `docs/evidence/` |
| Reproducere | [`docs/reproduce.md`](docs/reproduce.md) |
| Garanții și limite | [`docs/guarantees-and-limits.md`](docs/guarantees-and-limits.md) |
| Contracte și versionare | [`contracts/README.md`](contracts/README.md) |
| Proiectul #3: cloud (arhitectură, Terraform, CI/CD, procedura de desfășurare) | [`docs/cloud/README.md`](docs/cloud/README.md), [`docs/adr/ADR-003-cloud-digitalocean-terraform.md`](docs/adr/ADR-003-cloud-digitalocean-terraform.md) |

## Configurare

Toate setările vin din variabile de mediu; lista completă și valorile implicite sunt în [`.env.example`](.env.example). Fișierul `.env` nu intră în git.

## Structura

```
common/      cod comun: JSON/XML, correlationId, loguri JSON, erori
warehouse/   nodul DW: server.py, controller.py, repository.py, pg_repository.py, schema.sql
proxy/       reverse proxy: app.py, balancer.py, circuit_breaker.py, cache.py, retry.py
contracts/   OpenAPI v1 + scheme JSON
scripts/     seed, încărcare (p50/p95/p99), scenariul de eșec, consumator pull
tests/       unit, contract, infra, integration
docs/        arhitectură, ADR, scenariul de eșec, reproducere, garanții, cloud
deploy/      Terraform (DigitalOcean), cloud-init, actualizare rolling
.github/     CI (teste, Terraform, stiva Docker) și CD (GHCR + Terraform + rolling update)
```

## Proiectul #3 pe scurt

Infrastructura pentru DigitalOcean este descrisă integral ca cod în `deploy/terraform` (VPC, 4 droplet-uri cu containere, PostgreSQL și Valkey gestionate, firewall-uri) și verificată în CI, dar **nu a fost provizionată** (nu a fost folosit un cont cloud). Workflow-ul `CD` rulează numai după un `CI` reușit și rămâne dezactivat până la configurarea secretelor. Detalii și comenzile de desfășurare: [`docs/cloud/README.md`](docs/cloud/README.md).
