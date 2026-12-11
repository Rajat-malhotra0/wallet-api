# Wallet API

[Live sandbox](https://paise-wallet-api-rajat.vercel.app/) · [API reference](https://paise-wallet-api-rajat.vercel.app/docs)

`docker compose up --build` starts FastAPI and PostgreSQL. Open the [sandbox](http://localhost:8000/) or [API reference](http://localhost:8000/docs). Run the tests with `docker compose run --rm api pytest -q`.

The `app/` package contains routes, request and response schemas, wallet operations, and logging. The SQL schema is in `db/`, and the integration tests are in `tests/`.

Create two accounts (`POST /accounts`), deposit `1000` paise into the first (`POST /accounts/{id}/deposits`), then transfer `700` to the second (`POST /transfers`). Read both balances (`GET /accounts/{id}/balance`): 300 and 700. A further transfer of 700 is refused with `409 insufficient_funds`. Two concurrency tests check that no money appears or disappears: one races two transfers against one funded account, and the other sends 160 random transfers in both directions between four accounts, eight at a time, then checks every final balance.

Postgres locks both account rows in ID order and commits both balance changes together. Data lives in a named volume. Requests share a small connection pool, which cut median balance reads from about 11 ms to 2.5 ms locally and replaces connections lost when the database restarts. For deposits and transfers, send a fresh UUID in the optional `Idempotency-Key` header and reuse it on retries. The key and its first answer are saved in the same transaction as the money movement, so a retry gets that answer again, a refusal included, and a different request with the same key returns `409`. Only a server failure frees the key, because it rolls everything back. Keys are kept indefinitely. `docker compose exec -T db psql -U wallet -d wallet < db/schema.sql` upgrades a database created by an earlier version.

The API logs one JSON record per request with the route, status, timing, refusal or replay outcome, and the `X-Request-ID` sent back to the caller. Use synthetic data in the demo.

With more time, I’d add authentication and per-account ownership. Today an account ID works as a bearer secret: anyone who knows it can move money out, a transfer response shows the sender the recipient’s balance, and idempotency keys are global, so with real users one client’s key could collide with or replay another’s. I’d tie accounts and keys to the authenticated caller and return only the caller’s own balance.
