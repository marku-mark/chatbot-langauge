# FastAPI starter kit

A minimal [FastAPI](https://fastapi.tiangolo.com) app on Python 3.14, managed with [uv](https://docs.astral.sh/uv/). It serves a welcome screen at `/` and a JSON example at `/api`, with a test for each. It's a starting point: build the app the user asks for on top of it.

## Commands

| Task | Command |
|---|---|
| Install dependencies | `uv sync` |
| Run locally, reloading on changes | `uv run --env-file .env uvicorn app.main:app --reload --port 3000` |
| Run the tests | `uv run pytest` |
| Lint | `uv run ruff check .` |
| Check formatting | `uv run ruff format --check .` |
| Fix lint and formatting | `uv run ruff check --fix . && uv run ruff format .` |

Run the tests, the linter, and the formatting check after every change. All three must pass.

## Plan and Handoff Archive

This workflow applies to every agent and every task for which we make a plan, including planning-only requests.

- Keep one folder per task at `docs/plans/YYYY-MM-DD-short-task-name/`, using the date the plan was first made. Store the current plan in `plan.md` and the progress record in `handoff.md`. Reuse the same folder when the plan is revised or work resumes.
- Save the plan and initialize the handoff as soon as workspace writes are permitted, before implementation begins. When the current mode restricts file writes, preserve the plan in the conversation and save both files when writes are permitted. A saved plan records intent and does not grant implementation approval.
- Give each item in `plan.md` a stable ID such as `P1`, `P2`, or `P3`. Keep existing IDs when revising the plan and assign new IDs to new items.
- In `handoff.md`, keep a checklist of unfinished items in the order they should be tackled. Reference each item's plan ID and state its next action and any blocker. Keep an item open until its required verification passes. For pending verification, include the exact command or manual check and the expected result.
- Update the checklist after meaningful progress and before pausing or handing off. When every plan item is complete, write `All plan items complete.` Read both files before resuming.
- For work across repositories, keep the pair in the repository that owns the task and list the other repositories in the plan. Keep credentials and private data out of both files.

## Structure

- `app/main.py` creates the FastAPI app as `app` and registers routes. Cloud starts this module, so keep the app object there and named `app`.
- `app/welcome.html` is the Laravel Cloud welcome screen served at `/`. Replace it, and the `/` route, with the app's own home page or remove both for an API-only app.
- `tests/` holds pytest tests, which call the app through FastAPI's `TestClient`.
- `pyproject.toml` lists dependencies, and `uv.lock` pins them.

## Conventions

- Type every route's parameters and return value. FastAPI uses the types for validation and the OpenAPI docs at `/docs`.
- Use Pydantic models for request and response bodies.
- When `app/main.py` grows, move groups of routes into `app/routers/` as `APIRouter` modules and include them in `app/main.py`.
- Add dependencies with `uv add` (or `uv add --dev` for tools) so `uv.lock` stays in sync, and commit the lockfile.
- Don't add a `[build-system]` to `pyproject.toml`. The app runs from the repository and isn't installed as a package.

## On Laravel Cloud

- Cloud detects FastAPI and starts the app with `uvicorn app.main:app --host '' --port $PORT`. Cloud installs the dependencies from `uv.lock` during the build.
- The Python version comes from `.python-version`, read on every deploy.
- **Tailwind CSS from a CDN:** the welcome screen loads Tailwind's browser build (`@tailwindcss/browser@4`), which compiles classes in the browser. That suits prototyping, but Tailwind doesn't recommend it for production. For a production app, compile Tailwind with its standalone CLI and serve the CSS file, or write plain CSS. Cloud runs no frontend build for this kit, so commit the compiled file.
- Cloud sets `WEB_CONCURRENCY` to one worker per CPU core, and `APP_URL` to the environment's URL.

<!-- cloud:start -->

## Laravel Cloud

This app deploys to [Laravel Cloud](https://laravel.com/cloud) with no settings changed. Cloud detects the language and framework from the repository and fills in the build and start commands. Keep the app inside these rules so that stays true.

### Rules

- **Port:** listen on the port in the `PORT` environment variable (3000 if it's unset), on host `::` so both IPv4 and IPv6 connect. Cloud runs nginx on port 8080 in front of the app. Never hard-code a port.
- **Configuration:** read every setting from environment variables. In production Cloud sets them in the process environment; there's no `.env` file. `.env.example` lists what the app reads, for local development only.
- **No Dockerfile:** Cloud builds the image from the repository. Don't add a `Dockerfile`, `docker-compose.yml`, or `Procfile` unless this file says the kit uses one.
- **Ephemeral filesystem:** files written at runtime are lost on every deploy and restart, and replicas don't share them. Store data in a database, cache, or object storage.
- **Scale to zero:** an environment can sleep when idle and wake on the next request. Don't rely on in-memory state or timers in the web process.
- **Versions:** the language version is declared in the repository (see below). Change it there, and only to a version Cloud supports. An unsupported version fails the deploy.

### Adding resources

Attach resources to the environment in Cloud. Cloud injects their connection details as environment variables on the next deploy:

| Resource                   | Variables                                                                                    |
| -------------------------- | -------------------------------------------------------------------------------------------- |
| Postgres or MySQL database | `DATABASE_URL`                                                                               |
| Valkey cache               | `REDIS_URL`                                                                                  |
| Object storage bucket      | `AWS_BUCKET`, `AWS_ENDPOINT_URL`, `AWS_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` |

The Postgres `DATABASE_URL` ends in a `serverVersion` query parameter. Some drivers reject unknown parameters, so remove it before connecting if the driver complains.

Run background work as a custom worker background process on the environment, with its own command. Run migrations in the environment's deploy command, not at app startup.

### Managing the app

Use the [Laravel Cloud CLI](https://laravel.com/cloud/docs/api/cli) to deploy, read logs, change environment variables, and attach resources. It needs PHP 8.3 or later and Composer. Install it with `composer global require laravel/cloud-cli`, then run `cloud skills:install` to add Laravel Cloud skills to your agent. Run `cloud auth`, or set `LARAVEL_CLOUD_TOKEN` where a browser login isn't possible, and pass `-n` to every command so it never waits for input. A Laravel Cloud MCP server is coming and will cover the same tasks.

Cloud's documentation for agents is at https://laravel.com/cloud/docs/llms.txt, and runtime details are at https://laravel.com/cloud/docs/runtimes.
<!-- cloud:end -->
