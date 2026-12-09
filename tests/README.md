# Tests

- `tests/unit/`: no network, no services. Run with `uv run pytest tests/unit`.
- `tests/integration/`: needs Postgres (and later RabbitMQ). CI starts them as services and sets `TEST_DATABASE_URL` and `TEST_AMQP_URL`. Locally, start them with `docker compose up postgres rabbitmq` and export the same variables.
- `tests/load/`: load and chaos tests (Person A, phase 5).

`uv run pytest` with no arguments runs everything under `tests/` plus `Engine/tests/test_config.py`. The other files in `Engine/tests/` and `Backend/tests/` are old scripts that call live services; they are not collected and will be removed as their code is replaced.
