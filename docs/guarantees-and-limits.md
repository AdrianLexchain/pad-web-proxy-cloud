# Garanții și limite

## Garanții

| Proprietate | Cum este obținută | Verificare |
|---|---|---|
| Fiecare solicitare are un identificator stabil | `X-Correlation-ID` preluat sau generat de proxy, propagat la DW, returnat clientului, prezent în toate logurile | `test_correlation_id_is_propagated_and_generated`, `tests/integration` |
| Fiecare mesaj are identificator și versiune de schemă | `EmployeeUpdated`: `messageId`, `correlationId`, `messageType`, `schemaVersion`, `occurredAt` (UTC) | `test_responses_match_the_contract` |
| Aceeași modificare nu se aplică de două ori | `Idempotency-Key` UNIQUE în PostgreSQL; repetarea întoarce primul rezultat; altă încărcătură cu aceeași cheie: 409 | `test_parallel_duplicates_apply_once` (20 de fire, o singură aplicare) |
| PUT idempotent | upsert doar dacă datele diferă; versiunea nu crește la repetare | `test_put_is_idempotent`, `test_put_outcomes_and_versions` |
| Apel la distanță cu deadline explicit | proxy: 1 s pe încercare, 3 s pe cerere; DW: `statement_timeout` 2 s, așteptare conexiune din pool 2 s; Redis: 200 ms | `test_slow_node_is_cut_by_timeout_...` |
| Retry doar când semantica permite | doar GET/HEAD, maxim 3 încercări, backoff exponențial + jitter, pe alt nod | `test_post_is_not_retried`, `test_get_is_retried_on_another_node_and_breaker_opens` |
| Degradare controlată | circuit breaker per nod, verificări de sănătate, limitarea concurenței în proxy (503 `OVERLOADED`) și în DW | `docs/failure-scenario.md`, `test_load_shedding_when_inflight_limit_reached` |
| Cache fără date vechi după scriere prin proxy | invalidare prin generație la orice PUT/POST 2xx | `test_cache_hit_and_invalidation_on_put`, `tests/integration` |
| Configurație și secrete în afara codului | variabile de mediu, `.env.example` fără valori reale, `.env` ignorat de git | revizuire cod |

## Limite

- **Consistență cache:** o scriere care ocolește proxy-ul (direct pe un nod DW) sau o eroare Redis la invalidare lasă date vechi cel mult `CACHE_TTL_SECONDS` (30 s).
- **Puncte unice de eșec:** PostgreSQL, Redis (dar cache-ul este fail-open) și proxy-ul sunt instanțe unice în compose.
- **Cursorul metodei pull:** `seq` vine dintr-un `BIGSERIAL`; două tranzacții paralele pot face commit în altă ordine decât au primit `seq`, deci un consumator care citește exact în acel moment poate sări un mesaj. Atenuare: consumatorul recitește periodic o fereastră în urmă și deduplică după `messageId`.
- **Exactly-once nu este promis:** garanția este *at-most-once aplicare per Idempotency-Key* pe server și *at-least-once livrare* pentru consumatorii pull care deduplică.
- **Starea circuit breaker-ului** este locală fiecărui proces de proxy; mai multe instanțe de proxy ar învăța separat că un nod e lent.
- **Încărcare:** măsurătorile sunt dintr-o rulare locală (clientul pe aceeași mașină); nu reprezintă o capacitate de producție.
- **Securitate:** nu există autentificare; `/admin/fault` trebuie dezactivat (`FAULT_INJECTION_ENABLED=0`) în afara laboratorului.
