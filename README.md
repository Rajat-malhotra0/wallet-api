# Wallet API

[Live sandbox](https://paise-wallet-api-rajat.vercel.app/) · [API reference](https://paise-wallet-api-rajat.vercel.app/docs)

`docker compose up --build` starts FastAPI and PostgreSQL. Open the [sandbox](http://localhost:8000/) or [API reference](http://localhost:8000/docs). Run the tests with `docker compose run --rm api pytest -q`.

The `app/` package contains routes, request and response schemas, wallet operations, and logging. The SQL schema is in `db/`, and the integration tests are in `tests/`.

Create two accounts (`POST /accounts`), deposit `1000` paise into the first (`POST /accounts/{id}/deposits`), then transfer `700` to the second (`POST /transfers`). Read both balances (`GET /accounts/{id}/balance`): 300 and 700. A further transfer of 700 is refused with `409 insufficient_funds`. Two concurrency tests check that no money appears or disappears: one races two transfers against one funded account, and the other sends 160 random transfers in both directions between four accounts, eight at a time, then checks every final balance.

Postgres locks both account rows in ID order and commits both balance changes together. Data lives in a named volume. For deposits and transfers, send a fresh UUID in the optional `Idempotency-Key` header. A successful retry replays the original response, a different request with the same key returns `409`, and a refused write leaves the key available.

The API logs one JSON record per request with the route, status, timing, refusal or replay outcome, and the `X-Request-ID` sent back to the caller. Use synthetic data in the demo.

With more time, I’d add an append-only ledger so each balance can be reconciled against its deposits and transfers.
