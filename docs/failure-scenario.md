# Scenariul de eșec: un nod DW devine lent sau indisponibil sub încărcare

Scriptul `scripts/failure_scenario.py` pornește o încărcare constantă (20 de clienți în buclă închisă, GET pe angajați și pagini, cu `Cache-Control: no-cache` ca fiecare cerere să ajungă la un nod DW), injectează eșecul pe nodul `dw2`, îl elimină și măsoară p50 / p95 / p99 pe faze și pe ferestre de 5 s. Rezultatele complete sunt în `docs/evidence/*.json`.

## Mediul în care au fost obținute cifrele de mai jos

Rulare **locală, fără Docker**, pe un MacBook Apple M1 (8 nuclee, 8 GB RAM), macOS 14, Python 3.12, PostgreSQL 16 local: 3 procese DW (`python -m warehouse`, porturile 18081-18083), un proces proxy (`python -m proxy`, portul 18080, `CACHE_BACKEND=memory` pentru că Redis nu era instalat local; cache-ul nu influențează scenariul, care rulează cu `no-cache`). Clientul de încărcare rulează pe aceeași mașină, deci valorile absolute sunt optimiste; contează comparația dintre faze. Procedura identică pentru stiva Docker este în `docs/reproduce.md`.

## Varianta A: nod lent (întârziere 3 s pe fiecare cerere), cu circuit breaker

**Starea inițială:** 3 noduri sănătoase, circuite închise, 200 de angajați încărcați cu `scripts/seed.py`.

**Injectarea:** la t = 20 s, `POST http://127.0.0.1:18082/admin/fault {"delayMs": 3000}` pe `dw2`. Eliminare la t = 50 s (`{"delayMs": 0}`).

| Fază | Cereri | Debit (cereri/s) | p50 | p95 | p99 | max | > 500 ms | Erori |
|---|---|---|---|---|---|---|---|---|
| bază (0-20 s) | 94 733 | 4 737 | 4,1 ms | 5,1 ms | 6,6 ms | 47,7 ms | 0 | 0 % |
| eșec (20-50 s) | 114 033 | 3 801 | 4,8 ms | 6,9 ms | 10,7 ms | 1 058 ms | 24 | 0 % |
| recuperare (50-70 s) | 72 531 | 3 627 | 5,5 ms | 7,0 ms | 10,1 ms | 40,5 ms | 0 | 0 % |

**Comportamentul observat:**
- În prima fereastră după injectare, 20 de cereri aflate deja pe `dw2` ating timeout-ul de 1 s și sunt repetate pe `dw1`/`dw3` (de aici maximul ~1,05 s). După 3 eșecuri consecutive circuitul lui `dw2` se deschide; distribuția devine `dw1: 57 007, dw2: 19, dw3: 57 007`.
- La fiecare 5 s circuitul trece în *half-open* și lasă o singură cerere de probă; proba eșuează (o cerere > 500 ms pe fereastră) și circuitul se redeschide. La finalul fazei: `dw2` circuit `open`, deschis de 10 ori, 24 de eșecuri.
- Niciun client nu a primit eroare: toate cererile tăiate de timeout au fost repetate pe alt nod.

**Recuperarea:** după eliminarea întârzierii, prima probă half-open reușește, circuitul se închide și `dw2` revine în rotație (fereastra 50-55 s: `dw1: 5 771, dw2: 5 692, dw3: 5 771`).

**Starea finală:** toate circuitele `closed`, distribuție egală pe 3 noduri, p99 ≈ 9 ms.

## Varianta B: același nod lent, fără circuit breaker (comparație)

Proxy pornit cu `CB_FAILURE_THRESHOLD=1000000` (circuitul nu se deschide niciodată); fazele 10 s / 20 s / 10 s.

| Fază | Cereri | Debit (cereri/s) | p50 | p95 | p99 | max | > 500 ms |
|---|---|---|---|---|---|---|---|
| bază | 48 056 | 4 806 | 4,0 ms | 5,0 ms | 6,0 ms | 18,1 ms | 0 |
| eșec | 1 039 | 53 | 2,5 ms | 1 046 ms | 1 052 ms | 1 062 ms | 400 |
| recuperare | 45 474 | 4 800 | 4,0 ms | 4,9 ms | 5,7 ms | 16,1 ms | 0 |

Fără circuit breaker, fiecare a treia cerere așteaptă timeout-ul de 1 s înainte de retry: p95 urcă de la 5 ms la ~1 s, iar debitul scade de ~90 de ori, deși două noduri din trei sunt sănătoase. Timeout-ul și retry-ul singure păstrează corectitudinea (0 erori), dar nu și latența; circuit breaker-ul limitează impactul la câteva cereri pe interval de probă.

## Varianta C: nodul cade (procesul este oprit)

Injectarea: `kill <PID dw2>` la t = 10 s; recuperarea: `dw2` repornit la t = 30 s.

| Fază | Cereri | p50 | p95 | p99 | max | Erori |
|---|---|---|---|---|---|---|
| bază | 46 906 | 4,1 ms | 5,1 ms | 6,3 ms | 52,6 ms | 0 % |
| nod oprit | 97 705 | 4,0 ms | 4,8 ms | 5,6 ms | 87,5 ms | 0 % |
| recuperare | 70 686 | 4,1 ms | 5,1 ms | 6,0 ms | 26,2 ms | 0 % |

Conexiunea refuzată eșuează imediat (fără așteptare), circuitul se deschide după 3 eșecuri și, în ~1,5 s, verificarea activă marchează nodul `healthy: false`. După repornire, verificarea îl marchează din nou sănătos, proba half-open reușește și traficul revine. Extras din loguri: `docs/evidence/local-failure-down-log-excerpt.jsonl`, de exemplu:

```json
{"ts": "2026-12-14T09:05:01.042Z", "level": "WARNING", "component": "proxy", "event": "upstream_attempt_failed", "correlationId": "d2a96d64-8225-4216-8feb-34ef8759cce9", "node": "dw2", "attempt": 1, "maxAttempts": 3, "error": "ClientConnectorError", "circuit": "closed"}
{"ts": "2026-12-14T09:05:02.525Z", "level": "WARNING", "component": "proxy", "event": "upstream_health_changed", "node": "dw2", "healthy": false, "circuit": "open"}
{"ts": "2026-12-14T09:05:22.603Z", "level": "WARNING", "component": "proxy", "event": "upstream_health_changed", "node": "dw2", "healthy": true, "circuit": "half_open"}
```

## Aceleași scenarii în GitHub Actions (stiva Docker Compose completă)

Jobul `e2e` din `.github/workflows/ci.yml` rulează la fiecare push: construiește imaginile, pornește stiva (3 DW, PostgreSQL, Redis, proxy), rulează testele de integrare, încărcarea și două scenarii de eșec, apoi publică rezultatele ca artefact `e2e-results`. Valorile de mai jos sunt din rularea [49252560657](https://github.com/AdrianLexchain/pad-web-proxy-cloud/actions/runs/49252560657) (commit `50d7072`), copiate în `docs/evidence/ci/`. Runner-ul GitHub (VM Linux partajat, 4 vCPU) rulează și clientul de încărcare, deci latențele absolute sunt mai mari decât local.

| Încărcare, 15 s, 20 clienți | Cereri | Debit | p50 | p95 | p99 | Erori |
|---|---|---|---|---|---|---|
| cu cache Redis | 50 350 | 3 357/s | 5,6 ms | 7,7 ms | 14,4 ms | 0 % |
| fără cache | 22 251 | 1 484/s | 12,8 ms | 18,3 ms | 28,4 ms | 0 % |

| Scenariu | Fază | Cereri | p50 | p95 | p99 | max | > 500 ms | Erori | Distribuție |
|---|---|---|---|---|---|---|---|---|---|
| dw2 lent (3 s) | bază | 15 157 | 12,8 ms | 16,1 ms | 23,5 ms | 37,6 ms | 0 | 0 % | 5 052 / 5 053 / 5 052 |
| | eșec | 28 555 | 12,7 ms | 17,1 ms | 25,2 ms | 1 063 ms | 23 | 0 % | 14 275 / 4 / 14 276 |
| | recuperare | 22 285 | 12,8 ms | 17,8 ms | 24,4 ms | 42,7 ms | 0 | 0 % | 8 429 / 5 428 / 8 428 |
| dw2 oprit (`docker compose stop`) | bază | 14 778 | 12,9 ms | 17,1 ms | 28,4 ms | 40,2 ms | 0 | 0 % | 4 926 / 4 926 / 4 926 |
| | eșec | 30 103 | 12,8 ms | 16,8 ms | 21,8 ms | 111,9 ms | 0 | 0 % | 14 947 / 209 / 14 947 |
| | recuperare (`docker compose start`) | 29 697 | 13,0 ms | 17,0 ms | 21,2 ms | 29,2 ms | 0 | 0 % | 10 453 / 8 791 / 10 453 |

Concluziile sunt aceleași ca local: nodul defect iese din rotație, p99 nu se modifică semnificativ, nicio cerere nu eșuează, iar după recuperare distribuția revine la o treime pe nod.

Notă despre o corecție găsită în CI: prima rulare CI (înaintea commit-ului `50d7072`) a arătat p50 ≈ 43 ms fără cache pe Linux, față de 4 ms local pe macOS. Cauza: nodul DW scria antetele și corpul răspunsului în două apeluri, iar pe Linux algoritmul Nagle împreună cu ACK-ul întârziat amâna corpul cu ~40 ms. Handler-ul setează acum `TCP_NODELAY` (`disable_nagle_algorithm = True`), iar p50 a scăzut la 12,8 ms în CI. Măsurătorile locale de mai sus au fost făcute înaintea corecției; pe macOS efectul nu apărea.

## Garanția obținută
- Citirile (GET) rămân disponibile și corecte cât timp cel puțin un nod DW și PostgreSQL funcționează; un nod lent sau căzut afectează cel mult cererile aflate deja pe el și o cerere de probă la 5 s, fiecare limitată la timeout (1 s) + retry, sub deadline-ul de 3 s.
- Niciun retry nu este infinit: maxim 3 încercări, deadline 3 s, backoff cu jitter.
- Scrierile nu sunt dublate de proxy (fără retry pentru PUT/POST); repetarea de către client a unui POST cu aceeași `Idempotency-Key` nu aplică modificarea a doua oară.

## Ce nu acoperă soluția
- Căderea PostgreSQL: toate nodurile răspund 503 `DEPENDENCY_UNAVAILABLE`; doar răspunsurile deja în cache mai sunt servite (până la 30 s).
- Căderea proxy-ului: este o singură instanță (punct unic de eșec în compose).
- Un nod care răspunde rapid dar greșit (200 cu date incorecte) nu este detectat.
- O scriere aflată pe un nod care cade în timpul procesării: clientul primește 502/504 și nu știe dacă s-a aplicat; trebuie să repete cu aceeași `Idempotency-Key` (pentru PUT, repetarea este sigură prin definiție).
- Măsurătorile sunt locale (client și servere pe aceeași mașină), nu într-o rețea reală.
