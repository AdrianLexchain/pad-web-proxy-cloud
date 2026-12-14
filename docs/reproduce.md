# Instrucțiuni de reproducere

## 1. Teste automate (fără Docker)

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
ruff check .
pytest                       # unit + contract (+ infra dacă variabilele de mai jos sunt setate)
```

Testele care au nevoie de infrastructură reală rulează doar dacă sunt date adresele (în CI rulează cu containere service):

```bash
PAD_TEST_DATABASE_URL=postgresql://user:parola@localhost:5432/pad_test \
PAD_TEST_REDIS_URL=redis://localhost:6379/0 pytest tests/infra
```

Atenție: `tests/infra` golește tabelele din baza indicată; folosiți o bază separată.

## 2. Stiva completă cu Docker Compose

```bash
cp .env.example .env            # schimbați POSTGRES_PASSWORD
docker compose up -d --build --wait
curl -s localhost:8080/health/ready
python -m scripts.seed --url http://localhost:8080 --count 200
PAD_PROXY_URL=http://localhost:8080 pytest -m integration
```

Exemple de cereri:

```bash
curl -s "localhost:8080/v1/employees?offset=0&limit=5"
curl -s -H "Accept: application/xml" "localhost:8080/v1/employee?id=1"
curl -s "localhost:8080/v1/employee?id=1&format=xml"
curl -s -X PUT localhost:8080/v1/employee -H "Content-Type: application/json" \
     -d '{"id":1,"firstName":"Ion","lastName":"Rusu","department":"IT","position":"Dev","salary":2000}'
curl -s -X POST localhost:8080/v1/updates/employees -H "Content-Type: application/json" \
     -H "Idempotency-Key: 7b1d..." -d '{"id":1,"changes":{"salary":2500}}'
curl -s "localhost:8080/v1/updates/employees?since=0"
curl -s localhost:8080/_proxy/status
docker compose logs proxy | tail          # loguri JSON cu correlationId
```

## 3. Măsurători p50 / p95 / p99

```bash
python -m scripts.loadtest --url http://localhost:8080 --duration 30 --concurrency 20            # cu cache
python -m scripts.loadtest --url http://localhost:8080 --duration 30 --concurrency 20 --no-cache # fără cache
```

## 4. Scenariul de eșec

```bash
# nod lent: întârziere 3 s pe dw2 (port 8082 publicat doar pe 127.0.0.1)
python -m scripts.failure_scenario --proxy http://localhost:8080 --node-admin http://localhost:8082 \
       --mode slow --delay-ms 3000 --json results-slow.json

# nod care răspunde cu erori
python -m scripts.failure_scenario --node-admin http://localhost:8082 --mode errors

# nod oprit și repornit
python -m scripts.failure_scenario --inject-cmd "docker compose stop dw2" --recover-cmd "docker compose start dw2"

# comparație fără circuit breaker
CB_FAILURE_THRESHOLD=1000000 docker compose up -d proxy
python -m scripts.failure_scenario --node-admin http://localhost:8082 --mode slow
```

## 5. Rularea fără Docker (cum au fost obținute cifrele din docs/failure-scenario.md)

```bash
createdb pad_dw
for i in 1 2 3; do
  STORAGE_BACKEND=postgres DATABASE_URL=postgresql://localhost/pad_dw DW_NODE_ID=dw$i DW_PORT=1808$i \
  FAULT_INJECTION_ENABLED=1 python -m warehouse &
done
UPSTREAMS=http://127.0.0.1:18081,http://127.0.0.1:18082,http://127.0.0.1:18083 CACHE_BACKEND=memory \
PROXY_PORT=18080 python -m proxy &
python -m scripts.seed --url http://127.0.0.1:18080
python -m scripts.failure_scenario --proxy http://127.0.0.1:18080 --node-admin http://127.0.0.1:18082
```

## 6. Oprire

```bash
docker compose down        # păstrează volumul PostgreSQL
docker compose down -v     # șterge și datele
```
