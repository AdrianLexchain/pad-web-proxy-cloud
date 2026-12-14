# ADR-001: Nodul DW cu un fir pe conexiune și stocare partajată în PostgreSQL

**Stare:** acceptat (lab2-v1.0)

## Context
Nodul DW trebuie să proceseze concurent cereri HTTP (cerința „thread-per-request”), să aibă acces sigur la colecția de date din mai multe fire și să poată rula în mai multe instanțe în spatele proxy-ului. Instanțele nu trebuie să își sincronizeze datele între ele.

## Decizie
1. **Concurență:** `http.server.ThreadingHTTPServer` din biblioteca standard Python. Fiecare conexiune acceptată primește un fir propriu. Cu HTTP/1.0 aceasta este exact schema thread-per-request; cu HTTP/1.1 keep-alive (folosit de proxy) un fir servește succesiv cererile aceleiași conexiuni, deci fiecare cerere este tot procesată pe firul ei, fără blocarea altor conexiuni. Numărul de cereri procesate simultan este limitat de un `BoundedSemaphore` (`DW_MAX_CONCURRENT=64`); peste limită nodul răspunde 503 `OVERLOADED` în loc să acumuleze fire.
2. **Excludere reciprocă:** în implementarea în memorie, un `RLock` protejează toate colecțiile și se returnează copii. În PostgreSQL izolarea o asigură baza: `INSERT ... ON CONFLICT`, `SELECT ... FOR UPDATE` și indexul `UNIQUE` pe `Idempotency-Key`.
3. **Stocare:** o singură instanță PostgreSQL partajată de toate nodurile DW (pool `psycopg_pool`, `statement_timeout` 2 s). Nodurile nu au stare locală, deci oricare poate servi orice cerere.

## Alternative analizate
- **asyncio / event loop (ca în proxy):** mai puține fire, dar nu corespunde schemei cerute și ascunde modelul de concurență pe care laboratorul vrea să îl studiem.
- **Pool fix de fire (`ThreadPoolExecutor`):** limitează firele, dar cere un server propriu; aceeași limită se obține mai simplu cu semaforul.
- **Cassandra (recomandată în îndrumar):** scalare orizontală și scrieri rapide, dar consistență eventuală, fără tranzacții și fără constrângeri `UNIQUE`; idempotența ar cere *lightweight transactions* (Paxos) și un cluster de cel puțin 3 noduri cu >1 GB RAM fiecare. Pentru un volum de laborator, PostgreSQL oferă direct tranzacții ACID, o singură instanță și un serviciu gestionat în cloud (Proiectul #3).

## Consecințe
- Codul serverului rămâne mic și explicabil; firele blocate în I/O nu blochează alte conexiuni.
- Toate nodurile văd aceleași date imediat după commit; proxy-ul poate distribui orice cerere oricărui nod.
- Deduplicarea `POST` este garantată de baza de date, inclusiv pentru cereri identice trimise în paralel pe noduri diferite (testul `tests/infra/test_postgres_repository.py::test_parallel_duplicates_apply_once`).

## Limita cunoscută
PostgreSQL este un punct unic de eșec și o limită de scalare la scriere: dacă baza cade, nodurile DW răspund 503 `DEPENDENCY_UNAVAILABLE` (citirile din cache-ul proxy-ului mai funcționează până la expirarea TTL). Firele Python sunt limitate de GIL la procesare CPU; câștigul vine din suprapunerea așteptărilor de I/O, nu din paralelism de calcul.
