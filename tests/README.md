# Tests

- `tests/unit/`: no network, no services. Run with `uv run pytest tests/unit`.
- `tests/integration/`: needs Postgres 13+; the broker tests also need RabbitMQ 4 with the management plugin. Set `TEST_DATABASE_URL` to a server where the user may create databases, e.g. `postgresql://postgres@127.0.0.1:55432/postgres`. Each test module creates a fresh database, applies every file in `supabase/migrations/` in order, and drops it afterwards. Without `TEST_DATABASE_URL` these tests skip. CI provides Postgres as a service; locally use `docker compose up postgres` (A6) or any Postgres you have.
- Broker tests (`test_broker.py`) skip unless `TEST_AMQP_URL` (e.g. `amqp://localhost:5672/%2F`) and `TEST_RABBITMQ_API` (e.g. `http://localhost:15672`) are set. They load `infra/rabbitmq/definitions.json` and purge its queues, so point them at a throwaway broker only.
- `tests/load/`: load and chaos tests (Person A, phase 5).

`uv run pytest` with no arguments runs everything under `tests/` plus `Engine/tests/test_config.py`. The other files in `Engine/tests/` and `Backend/tests/` are old scripts that call live services; they are not collected and will be removed as their code is replaced.
