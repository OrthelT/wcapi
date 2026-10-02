# Handoff: ESI caching API — toy implementation

## Goal
Build a toy version of a shared backend for several collaborators. It pulls EVE Online ESI data on a schedule, caches it in a database and serves it through our own OpenAPI 3 REST API. Frontend apps in various languages call this API, never ESI directly.

The toy should prove the architecture end to end. It is not meant to cover all of ESI.

## Decisions already made
- **Framework: FastAPI.** One set of Pydantic models drives request validation, handler types and the OpenAPI spec, so they can't drift. This matters with multiple contributors.
- **Ingest is separate from serving.** A worker pulls from ESI and writes to the database. The API reads only from the database. No live ESI calls on the request path.
- **We own our API schema.** Map ESI data into our own response models; never pass ESI shapes through. ESI changes shapes at each compatibility date (e.g. 2026-08-18 renamed `tax_rate` → `tax_rates` on corporation info), and we don't want that breaking frontends.
- **Auth and roles live in dependencies, not middleware.** FastAPI middleware is app-wide only, so use it just for CORS, logging and request IDs. Scoped concerns go on `APIRouter(dependencies=[...])` so they're scoped per router and appear in the OpenAPI spec as security schemes.

## Toy scope
1. **Ingest worker** for two public routes:
   - `GET /universe/regions/` (region IDs), then region names
   - `GET /markets/{region_id}/history/` for one or two regions (The Forge, 10000002, to start)
2. **Database** tables for regions and market history. Each fetched resource also stores its `ETag`, `Last-Modified`, `Expires` and `fetched_at`.
3. **API** under `/api`:
   - `GET /api/markets/regions`
   - `GET /api/markets/regions/{region_id}/history`
   - Responses include `fetched_at` and set `ETag` / `Cache-Control`.
4. **Stub auth**: a bearer-token dependency (`authenticate_jwt`) plus a `require_feature("MARKETS")` dependency factory on the markets router. Fake users and tokens are fine for the toy.
5. **Spec check**: commit the generated `openapi.json`. Add a test or CI step that fails if `app.openapi()` differs from the committed file.

## ESI rules the worker must follow
- Spec: `https://esi.evetech.net/meta/openapi.json` (OpenAPI 3.1). The Swagger 2.0 `latest/swagger.json` is retired, so ignore any older tooling built on it.
- Send `X-Compatibility-Date` on every request, pinned in one config value. Check `https://esi.evetech.net/meta/compatibility-dates` for the current dates (2026-08-18 was the latest we saw).
- Send a descriptive `User-Agent`: app name, version, contact.
- Use conditional requests with `If-None-Match` / `If-Modified-Since`. A 304 costs 1 token versus 2 for a 200. Refresh only after `Expires`.
- Rate limits: token buckets per route group. Read the `X-Ratelimit-Group/Limit/Remaining/Used` headers, slow down as `Remaining` gets low, and on a 429 honour `Retry-After`. Buckets are keyed per source IP for public routes and per application+character for authenticated routes.
- Legacy error limit: routes not yet on the new limiter allow at most 100 non-2xx/3xx responses per minute. Past that, ESI returns 420 on **every** route. Add a per-job circuit breaker on 4xx rates.
- Schedule jobs by stagger ("N minutes after the last run finished"), not by fixed cron.
- Docs: https://developers.eveonline.com/docs/services/esi/rate-limiting

## Stack and conventions
- Python, managed with **uv**; **ruff** for linting; a type checker (pyright or mypy) in CI; **pytest**.
- **httpx** (async) for ESI calls.
- Dependencies use the `Annotated[..., Depends(...)]` style, e.g. `CurrentUser = Annotated[User, Depends(authenticate_jwt)]`.
- **House rule:** no blocking I/O inside `async def` handlers. Either use async drivers throughout or write plain `def` handlers.
- ESI ingest types may be generated from ESI's spec with `datamodel-code-generator`, but they stay internal to the worker.

## Open questions to settle first
- **Database driver.** We're likely to use Turso/SQLite. Check the current async support in the Turso Python bindings. If it's sync-only, the API handlers must be plain `def`.
- **Worker runtime.** Choose between a separate process with a simple asyncio loop or a scheduler library (APScheduler, arq). For the toy, prefer the simplest thing that supports staggered scheduling.
- **Project layout.** The worker and the API should share the database models but run as separate entry points.

## Instructions for Claude Code
- Check current documentation (FastAPI, Pydantic, httpx, the Turso bindings, ESI) before writing code. Use current syntax only, nothing deprecated. If unsure, say so.
- Start with the database schema and the ingest worker for `/universe/regions/`. Then build the API read path. Then add auth dependencies and the spec check.
- Keep it small. This is a toy to validate the design.
