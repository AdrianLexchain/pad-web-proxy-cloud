# Contracte

| Fișier | Ce descrie |
|---|---|
| `openapi-v1.yaml` | API-ul HTTP al nodurilor DW (expus neschimbat și prin proxy), OpenAPI 3.1 |
| `schemas/error-v1.schema.json` | Contractul de eroare comun pentru DW și proxy |
| `schemas/message-envelope-v1.schema.json` | Mesajul `EmployeeUpdated` (schemaVersion 1) citit prin metoda pull |

## Reguli de versionare

- Versiunea majoră este în cale (`/v1`). O schimbare incompatibilă (câmp șters sau redenumit, tip schimbat, sens nou al unui cod de stare) primește `/v2`, iar `/v1` rămâne servit până la retragerea anunțată.
- Schimbările compatibile (câmp opțional nou, endpoint nou, cod de eroare nou) rămân în `/v1` și cresc versiunea minoră din `info.version`.
- Clienții ignoră câmpurile necunoscute (tolerant reader); serverul ignoră câmpurile de intrare necunoscute.
- Mesajele au `schemaVersion`; un consumator care primește o versiune necunoscută nu o procesează și o raportează.

## Semantica erorilor

| HTTP | `code` | `retryable` | Sens |
|---|---|---|---|
| 400 | `INVALID_REQUEST` | nu | parametri sau corp greșit, lipsește `Idempotency-Key` |
| 404 | `NOT_FOUND` | nu | angajat sau rută inexistentă |
| 405 | `METHOD_NOT_ALLOWED` | nu | metoda nu e suportată pe cale (antet `Allow`) |
| 406 | `NOT_ACCEPTABLE` | nu | clientul nu acceptă nici JSON, nici XML |
| 409 | `IDEMPOTENCY_CONFLICT` | nu | aceeași cheie de idempotență cu alt corp |
| 413 | `PAYLOAD_TOO_LARGE` | nu | corp > 1 MB |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | nu | corpul nu este JSON sau XML |
| 422 | `VALIDATION_FAILED` | nu | corpul nu respectă schema (lista în `details`) |
| 502 | `BAD_GATEWAY` | da | proxy: conexiunea la nodul DW a eșuat |
| 503 | `OVERLOADED`, `DEPENDENCY_UNAVAILABLE`, `NO_HEALTHY_UPSTREAM`, `FAULT_INJECTED` | da | supraîncărcare sau dependență indisponibilă; antet `Retry-After` |
| 504 | `UPSTREAM_TIMEOUT` | da | proxy: termenul limită a expirat; pentru POST rezultatul este necunoscut, se repetă cu aceeași `Idempotency-Key` |

Compatibilitatea este verificată de `tests/contract/test_openapi_contract.py`.
