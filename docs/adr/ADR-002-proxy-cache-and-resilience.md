# ADR-002: Proxy propriu cu cache Redis pe generații, round-robin și circuit breaker

**Stare:** acceptat (lab2-v1.0)

## Context
Toate cererile clienților trec printr-un reverse proxy care trebuie să: păstreze conexiunile (smart proxy), reducă timpul de răspuns prin cache și distribuie încărcarea pe mai multe noduri DW. Scenariul critic al etapei: un nod devine lent sau indisponibil sub încărcare; sistemul trebuie să se degradeze controlat.

## Decizie
- **Proxy propriu în Python (aiohttp, asyncio):** un singur event loop, `ClientSession` cu pool de 100 conexiuni keep-alive spre nodurile DW (keep-alive 10 s, sub timeout-ul de 30 s al DW).
- **Round-robin** peste nodurile marcate sănătoase de verificarea activă (`/health/ready` la 2 s) și al căror **circuit breaker** permite trafic (3 eșecuri consecutive deschid circuitul pentru 5 s; apoi o singură cerere de probă).
- **Timeout 1 s pe încercare și deadline 3 s pe cerere.** **Retry doar pentru GET**, maxim 3 încercări, fiecare pe alt nod, cu backoff exponențial și *full jitter* (50-400 ms). PUT și POST nu sunt repetate de proxy; la timeout clientul primește 504 cu indicația de a repeta cu aceeași `Idempotency-Key`.
- **Cache Redis (cache-aside)** doar pentru `GET /v1/employees` și `GET /v1/employee`, TTL 30 s, cheie cu format (JSON/XML separat). **Invalidare prin generație:** orice PUT/POST reușit face `INCR` pe un contor inclus în toate cheile. Cache-ul este *fail-open*: dacă Redis nu răspunde în 200 ms, cererea merge la DW.
- **Limitarea concurenței:** peste 200 de cereri în curs spre DW, proxy-ul răspunde imediat 503 `OVERLOADED` cu `Retry-After`.

## Alternative analizate
- **Nginx / HAProxy:** mai rapide și verificate în producție, dar cache-ul cu invalidare la scriere, retry doar pentru GET și jurnalul de cereri ar fi fost configurare, nu cod de explicat la laborator.
- **Invalidare pe chei (DEL pe angajat și pe pagini):** precisă, dar paginile care conțin angajatul sunt greu de enumerat; generația invalidează tot dintr-o operație atomică și elimină cursa „o citire veche se scrie în cache după o scriere nouă”.
- **Least-connections:** mai bun la noduri eterogene, dar round-robin este cerut explicit și este suficient pentru noduri identice.

## Consecințe
- În scenariul de eșec măsurat (docs/failure-scenario.md) un nod lent este scos din rotație după 3 eșecuri; p99 rămâne de ordinul milisecundelor, iar fără circuit breaker p95 urcă la ~1 s.
- Fiecare citire face un GET în plus în Redis (generația).

## Limita cunoscută
Invalidarea este globală: o scriere golește tot cache-ul angajaților, deci la multe scrieri rata de HIT scade. Scrierile trimise direct la un nod DW (ocolind proxy-ul) nu invalidează cache-ul: datele pot fi vechi cel mult TTL = 30 s. Circuit breaker-ul și contoarele sunt locale fiecărei instanțe de proxy.
