# Arhitectura (Proiectul #2)

![Arhitectura](img/architecture.svg)

Aceeași diagramă în Mermaid (se afișează direct pe GitHub):

```mermaid
flowchart TB
    S["Noduri de stocare<br/>PUT /v1/employee"] --> P
    C["Clienți<br/>GET JSON/XML, POST modificări"] --> P
    U["Noduri sursă (pull)<br/>GET /v1/updates/employees?since=N"] --> P
    P["Reverse proxy :8080<br/>correlationId, cache, round-robin,<br/>circuit breaker, timeout, retry GET,<br/>limitare concurență, pool keep-alive"]
    P <--> R[("Redis<br/>cache TTL + generație<br/>jurnal scrieri")]
    P --> D1["DW dw1<br/>ThreadingHTTPServer"]
    P --> D2["DW dw2<br/>ThreadingHTTPServer"]
    P --> D3["DW dw3<br/>ThreadingHTTPServer"]
    P -. "health /health/ready la 2 s" .-> D1 & D2 & D3
    D1 & D2 & D3 --> DB[("PostgreSQL<br/>employees, employee_updates")]
```

## Componente

| Componentă | Cod | Rol |
|---|---|---|
| Nod DW | `warehouse/` | server HTTP concurent; `server.py` (fire, keep-alive, limitare), `controller.py` (maparea cererilor pe operații), `repository.py` / `pg_repository.py` (stocare) |
| Proxy | `proxy/` | `app.py` (fluxul cererii), `balancer.py` (round-robin), `circuit_breaker.py`, `cache.py` (Redis), `retry.py` |
| Comun | `common/` | format JSON/XML, correlationId, loguri JSON, contractul de eroare |
| Contracte | `contracts/` | OpenAPI v1, schema erorii, schema mesajului `EmployeeUpdated` |

## Fluxul unei citiri (GET)

1. Proxy-ul preia `X-Correlation-ID` sau generează unul (UUID) și îl trimite mai departe și înapoi clientului.
2. Formatul (JSON/XML) se negociază din `?format=` sau `Accept`; formatul face parte din cheia de cache.
3. Cache: cheia `pad:cache:v1:g<generație>:<format>:<cale>?<query sortat>`. La HIT răspunsul vine din Redis (antet `X-Cache: HIT`) fără niciun apel spre DW.
4. La MISS: dacă proxy-ul are deja `MAX_INFLIGHT` cereri în curs, răspunde imediat 503 `OVERLOADED`.
5. Round-robin alege următorul nod sănătos al cărui circuit permite trafic. Cererea folosește o conexiune persistentă din pool, cu timeout de 1 s.
6. Timeout, eroare de conexiune sau 502/503/504: încă o încercare pe **alt** nod, după backoff exponențial cu jitter (maxim 3 încercări, deadline total 3 s). Eșecurile se numără în circuit breaker-ul nodului.
7. Răspunsul 200 se salvează în cache cu TTL 30 s.

## Fluxul unei scrieri (PUT / POST)

1. Proxy-ul trimite cererea o singură dată (fără retry: rezultatul unei scrieri întrerupte este ambiguu).
2. Nodul DW scrie în PostgreSQL. `PUT` este idempotent prin natura lui (aceleași date = aceeași stare, aceeași versiune). `POST /v1/updates/employees` cere antetul `Idempotency-Key`; cheia este `UNIQUE` în tabelul `employee_updates`, deci o cerere repetată nu aplică modificarea a doua oară și primește același `messageId`.
3. După un răspuns 2xx proxy-ul incrementează contorul de generație din Redis: toate intrările vechi din cache devin inaccesibile.
4. Proxy-ul notează în jurnal (Redis, TTL 15 min) nodul, starea și numărul de încercări: `GET /_proxy/journal/<correlationId>`.

## Metoda pull pentru nodurile sursă

`GET /v1/updates/employees?since=N` întoarce mesajele `EmployeeUpdated` cu `seq > N` și `nextSince`. Consumatorul (`scripts/source_node_pull.py`) păstrează cursorul într-un fișier și elimină duplicatele după `messageId`.

## Endpoint-uri de diagnostic

| Endpoint | Unde | Ce arată |
|---|---|---|
| `/health/live` | DW, proxy | procesul răspunde |
| `/health/ready` | DW | PostgreSQL răspunde la `SELECT 1` în 1 s (altfel 503 `dependency_unavailable`) |
| `/health/ready` | proxy | există cel puțin un nod DW sănătos; `cache: ok/degraded` |
| `/_proxy/status` | proxy | per nod: sănătos, starea circuitului, cereri, eșecuri; statistici cache |
| `/admin/fault` | DW (port direct, doar cu `FAULT_INJECTION_ENABLED=1`) | injectare întârziere / erori |
