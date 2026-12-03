# FastAPI starter kit

A minimal FastAPI app on Python 3.14, ready to deploy to [Laravel Cloud](https://laravel.com/cloud) and built as a starting point for coding agents.

```sh
uv sync
cp .env.example .env # First setup only
uv run --env-file .env uvicorn app.main:app --reload --port 3000
```

The app runs on http://localhost:3000. Run the tests with `uv run pytest`.

## Connect to Battlefront

- Set Python's `CAPSTONE_BASE_URL` to the Laravel base URL. Use `http://127.0.0.1:8000` locally or your Laravel staging origin in the Python app's Laravel Cloud environment. The guest gateway appends `/api/v1/chatbot`. Keep the gateway local or behind staging access controls.
- Set Laravel staging's `CHATBOT_LANGUAGE_HINT_ORIGIN` to the Python helper's private HTTPS base URL. Laravel appends `/internal/v1/language-hint`. The helper also needs a reviewed model artifact and a shared server-side token. The [staging runbook](.chatbot-toolkit/README.md#language-hint-evaluation-and-staging) covers model training, observation, and rollback.
- The [dialogue suggestion runbook](.chatbot-toolkit/README.md#public-dialogue-suggestions) covers local replay, artifact configuration, and staging observation for the separate private dialogue endpoint.

Agents: read [AGENTS.md](AGENTS.md) first.
