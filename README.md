# finOps

[![CI](https://github.com/hiteshtiwari/finops/actions/workflows/ci.yml/badge.svg)](https://github.com/hiteshtiwari/finops/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![React](https://img.shields.io/badge/react-18-61dafb)

Azure daily cost analytics. It loads daily costs for every subscription, shows them in a comparison dashboard, attributes Data Factory cost to pipelines and activities, and includes a Claude agent that explains cost hikes by business vertical, tenant, subscription, service or any tag.

## Screenshots
Filters: vertical, tenant, subscription, service, currency, range, granularity and any tag.

![Dashboard filters](docs/images/filters.png)

Daily spend, change against the previous period and active hikes.

![Daily cost by service](docs/images/daily-cost.png)

Top services for the period, and a period-over-period comparison.

![Top services](docs/images/top-services.png)
![Period comparison](docs/images/period-comparison.png)

Cost hikes by vertical and service: today, against yesterday, against last week, and 7 days against the prior 7.

![Cost hikes](docs/images/cost-hikes.png)

## Features
- Daily Azure cost per subscription, service, resource and any resource tag, loaded incrementally (complete D-1 days only).
- Every cost kept in the billing currency and in USD.
- Dashboard with day, week (Monday start) and month views, period comparison and hike detection.
- Data Factory cost attributed to pipelines and activities.
- A Claude agent that explains cost hikes by vertical, tenant, subscription, service or any tag.
- Works across any number of subscriptions the service principal can read.

## Architecture
```
Azure Cost Management (Query API / Exports)   Azure Data Factory run logs
                  \                              /
                   v                            v
          backend/finops/ingest  ->  SQLite (data/finops.db)
                                          |
                  analytics + hike detection + ADF allocation
                                          |
                FastAPI (/api/*, /healthz) --- Claude agent (tool use)
                                          |
                      React dashboard (served by FastAPI or Vite)
```

```
backend/    Python: ingestion (Query API, Exports, ADF run logs), SQLite, hike detection, FastAPI, agent
frontend/   React + Vite + Recharts dashboard
deploy/     Azure Web App scripts
docs/       Deployment guide
.claude/    finops-reviewer agent and /review command
```

## Prerequisites
- Python 3.12 or newer, and Node.js 20 or newer (Node is only needed for the dev dashboard and for building it).
- An Azure service principal with **Reader** and **Cost Management Reader** on every subscription to analyse. Grant them at a management group to cover new subscriptions automatically.
- An Anthropic API key with credit, for the cost agent only. Everything else works without it.

## Ways to run it

| # | Option | Best for | Guide |
|---|---|---|---|
| 1 | **Local, development** (`start.ps1` or two terminals) | Working on the code | [Quick start](#quick-start-local) |
| 2 | **Local, production-style** (`python -m finops.cli serve`) | One process serving UI + API, no Node needed | [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#2-local-production-style) |
| 3 | **Docker / Docker Compose** | Any server, VM or container host | [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#3-docker) |
| 4 | **Azure Web App, container** (`deploy/azure-webapp.ps1`) | Hosted, managed identity, no PC needed | [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#4-azure-web-app-container) |
| 5 | **Azure Web App, code** (zip deploy) | Hosted without Docker or a registry | [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#5-azure-web-app-code-zip) |

Options 2-5 run a single process that serves the dashboard and API on one port and can run the daily ingest itself. Options 3-5 require `APP_PASSWORD`: with `APP_ENV=production` the app refuses to start without it.

Options 3, 4 and 5 are written but **not yet tested end to end** (this machine has no Docker or Azure CLI). Options 1 and 2 are tested.

## Quick start (local)
1. `copy .env.example .env` and fill in the Azure service principal (needs **Reader** and **Cost Management Reader** on the subscriptions), `ANTHROPIC_API_KEY` and your tag keys.
2. Backend: `cd backend; python -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt`
3. Frontend: `cd frontend; npm install`
4. Load data: `cd backend; .\.venv\Scripts\python -m finops.cli daily`
5. Start: `.\start.ps1` (add `-OpenBrowser`), then open <http://localhost:5173>. Stop with `.\stop.ps1`.

`start.ps1` runs the API on :8000 and the dashboard on :5173 in the background and writes logs to `logs\`. A scheduled task, "finOps Start Servers", can run it at login; remove it with `Unregister-ScheduledTask "finOps Start Servers" -Confirm:$false`. For auto-reload while developing, run `uvicorn finops.api:app --reload` in `backend/` and `npm.cmd run dev` in `frontend/`.

## Loading data (from `backend/`)
| Command | What it does |
|---|---|
| `python -m finops.cli daily` | The scheduled job: incremental ingest up to D-1, then ADF run logs, exports if configured, and a backup if `BACKUP_DIR` is set |
| `python -m finops.cli ingest-query [days]` | Complete days up to D-1 (UTC) from the Cost Management Query API for all visible subscriptions. Incremental: it restarts from the last loaded day and re-pulls 3 days because Azure revises recent costs. The first load covers 35 days. Pass `days` to force a backfill. |
| `python -m finops.cli ingest-adf [days]` | Data Factory run logs plus billed meter cost, used for pipeline/activity cost |
| `python -m finops.cli ingest-exports` | Daily export CSVs from `EXPORT_LOCAL_DIR` or a blob container. Export rows override query rows for the same subscription and day. |
| `python -m finops.cli backup [dir]` | Copy the database to `dir` (default `BACKUP_DIR`), keeping the newest `BACKUP_KEEP` files |
| `python -m finops.cli seed-mock` / `clear-mock` | Synthetic data for offline testing |
| `python -m finops.cli hikes` | Print detected hikes |
| `python -m finops.cli serve` | Run API + dashboard in one process (see [options 2-5](#ways-to-run-it)) |

The Windows task "finOps Daily Ingest" runs `daily` at 14:00 local time, which is after Azure has closed the previous UTC day. Hosted options run the same job inside the app at `SCHEDULE_UTC` (default 08:30 UTC).

## How the data works
- **Complete days only.** Azure usage dates are UTC, so today is never loaded; the newest day is D-1 and can still rise slightly for a day or two.
- **Tags.** In Query API mode, tags are looked up from Azure Resource Manager for each resource (falling back to its resource group). Azure keeps no tag history, so each day carries the tags the resource had when it was loaded. Re-run `ingest-query 35` after tagging to re-tag recent days. Resources without a tag show as `Unassigned`.
- **Any tag is a dimension:** group or filter by `tag:<key>` (case-insensitive). `TAG_VERTICAL` and `TAG_TENANT` only decide which tags feed the built-in "vertical" and "tenant" views.
- **Currency.** Every cost is stored in the billing currency and in USD. Switch in the dashboard or pass `currency=usd`. Do not add the two together.
- **Weeks start Monday** (ISO week numbers). Incomplete weeks and months are labelled WTD and MTD.
- **Data Factory.** Azure bills ADF per meter, not per pipeline, so pipeline and activity cost is the real billed meter cost spread over each activity's logged usage (DIU-hours, activity hours, run counts). Cost that cannot be attributed shows as `(unallocated)`. Azure keeps run logs for 45 days.

## Hike rule
A group (for example vertical + service) is a hike when any of these rises by at least `HIKE_MIN_ABS` (or `HIKE_MIN_ABS_USD` when viewing USD) **and** at least `HIKE_MIN_PCT` percent: the last complete day against the day before, against the same weekday last week, or the last 7 days against the 7 days before. A comparison whose baseline predates the first loaded day is skipped, not treated as zero.

## Multiple subscriptions
The ingest loops over every subscription the service principal can see. Set `AZURE_SUBSCRIPTION_IDS` to limit it. A subscription without the two roles is skipped, so check the ingest log if one is missing. New subscriptions are backfilled for 35 days on their first run. Subscriptions in another tenant need a separate service principal, which is not supported. If subscriptions bill in different currencies, use the USD view for totals.

## Troubleshooting
| Symptom | Cause and fix |
|---|---|
| Dashboard shows "Unexpected end of JSON input" | The API is not running. Run `.\start.ps1` and check `logs\api.err.log`. |
| Cost agent returns "no API credit left" | The `ANTHROPIC_API_KEY` belongs to an organization without credit. Create a key in the organization that has it and restart. |
| A subscription is missing | The service principal lacks Reader or Cost Management Reader on it. |
| Most cost shows as `Unassigned` | The resources have no tag with the configured key. Tag them, then run `ingest-query 35`. |
| Newest day looks low | Azure revises recent days. The ingest re-pulls the last 3 days each run. |
| `npm.ps1 cannot be loaded` | Use `npm.cmd`, because the PowerShell execution policy blocks `npm.ps1`. |

## Configuration
Settings come from environment variables (or `.env` locally). `.env.example` lists them all with comments; [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#configuration-reference) explains each.

## Security
- With `APP_PASSWORD` set, the dashboard and API require HTTP Basic auth; only `/healthz` is public.
- `APP_ENV=production` refuses to start without `APP_PASSWORD`, unless `AUTH_DISABLED=true` because something in front (for example App Service Easy Auth) already authenticates users.
- Hosted deployments use a managed identity, so no Azure client secret is stored. Keep `.env` out of version control and images (already in `.gitignore` and `.dockerignore`).

## Tests, lint and CI
```
cd backend
.\.venv\Scripts\pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\ruff check . --exclude .venv
```
`.github/workflows/ci.yml` runs the same checks, builds the dashboard and builds the Docker image.

## Contributing
Issues and pull requests are welcome. Run the tests and lint (see above) before opening a pull request, and use `/review` in Claude Code to check changes against the project rules. Never commit `.env` or any cost data.

## License
[MIT](LICENSE)

## Reviewing code and docs
The `finops-reviewer` agent reviews the code and the Markdown against this project's rules (cost correctness, security, production readiness, doc accuracy). In Claude Code, run `/review` for the whole repo, `/review docs` for Markdown only, or `/review backend/finops/analytics.py` for one file. It reports findings and never edits files.
