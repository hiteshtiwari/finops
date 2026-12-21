# Deployment guide

Five ways to run finOps. All of them serve the same app: a FastAPI backend that also serves the built dashboard.

| # | Option | Needs | Daily ingest | Tested |
|---|---|---|---|---|
| 1 | Local, development | Python, Node | Windows Task Scheduler or `daily` by hand | Yes |
| 2 | Local, production-style | Python (and a one-time `npm run build`) | In-app scheduler or Task Scheduler/cron | Yes |
| 3 | Docker / Compose | Docker | In-app scheduler | Not yet |
| 4 | Azure Web App, container | Azure CLI | In-app scheduler | Not yet |
| 5 | Azure Web App, code (zip) | Azure CLI, Node (to build) | In-app scheduler | Zip build only |

## 1. Local, development
See the README quick start. The dashboard runs on Vite (:5173) and proxies `/api` to the API (:8000).

## 2. Local, production-style
One process, one port, the built UI served by the API.

```powershell
cd frontend; npm ci; npm run build           # once, and after UI changes
cd ..\backend
$env:APP_ENV = "production"
$env:APP_PASSWORD = "choose-a-strong-password"
$env:SCHEDULER_ENABLED = "true"              # optional: run the daily ingest inside the app
.\.venv\Scripts\python -m finops.cli serve   # http://127.0.0.1:8000
```
The app finds the dashboard in `frontend/dist` (or `backend/static`). Set `HOST=0.0.0.0` only if other machines should reach it.

## 3. Docker
```bash
cp .env.example .env        # set APP_PASSWORD, ANTHROPIC_API_KEY, Azure credentials, tag keys
docker compose up -d --build
```
Open <http://localhost:8000>. Data persists in the `finops-data` volume, mounted at `/data`. The container runs as a non-root user with a read-only filesystem, one process, and a health check on `/healthz`.

Plain Docker:
```bash
docker build -t finops .
docker run -d -p 8000:8000 -v finops-data:/data --env-file .env -e APP_PASSWORD=... finops
```
Authentication to Azure here uses the service principal in `.env`. On a VM or host with a managed identity, leave the `AZURE_*` variables unset instead.

The same image runs on Azure Container Apps, App Service, or any container host. Keep it at **one replica**.

## 4. Azure Web App, container
Builds the image in Azure Container Registry (no local Docker), creates the plan and app, and gives the app a managed identity with **Reader** and **Cost Management Reader** on the cost subscription.

```powershell
az login
.\deploy\azure-webapp.ps1 -SubscriptionId <guid> -AppName finops-yourname `
    -AdminPassword (Read-Host -AsSecureString) -AnthropicApiKey (Read-Host -AsSecureString)
```
Prerequisites: Azure CLI and permission to create role assignments (Owner or User Access Administrator). The script costs roughly $18 a month (Basic registry plus B1 plan). The app URL is `https://<AppName>.azurewebsites.net`. Role assignments can take a few minutes; if the first ingest fails, restart the app. Re-run the script to deploy a new image.

> Run it against a throwaway resource group first: it has not been tested end to end.

## 5. Azure Web App, code (zip)
No Docker or registry. The package is the backend code, `requirements.txt` and the built dashboard in `static/`.

```powershell
.\deploy\package-webapp-zip.ps1              # builds deploy\finops-webapp.zip

$rg = "rg-finops"; $app = "finops-yourname"; $sub = "<cost-subscription-guid>"
az group create -n $rg -l centralindia
az appservice plan create -g $rg -n "$app-plan" --is-linux --sku B1 --number-of-workers 1
az webapp create -g $rg -p "$app-plan" -n $app --runtime "PYTHON:3.12"
az webapp identity assign -g $rg -n $app
$principal = az webapp identity show -g $rg -n $app --query principalId -o tsv
foreach ($r in "Reader","Cost Management Reader") {
  az role assignment create --assignee-object-id $principal --assignee-principal-type ServicePrincipal --role $r --scope "/subscriptions/$sub"
}
az webapp config appsettings set -g $rg -n $app --settings `
  SCM_DO_BUILD_DURING_DEPLOYMENT=true WEBSITES_PORT=8000 HOST=0.0.0.0 PORT=8000 `
  APP_ENV=production APP_PASSWORD=<password> SCHEDULER_ENABLED=true `
  DB_PATH=/home/data/finops.db BACKUP_DIR=/home/data/backups `
  AZURE_SUBSCRIPTION_IDS=$sub ANTHROPIC_API_KEY=<key>
az webapp config set -g $rg -n $app --startup-file "python -m finops.cli serve" --always-on true
az webapp deploy -g $rg -n $app --src-path deploy\finops-webapp.zip --type zip
```
Leave `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` and `AZURE_CLIENT_SECRET` unset so the managed identity is used.

## Configuration reference
| Variable | Default | Meaning |
|---|---|---|
| `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` | empty | Service principal. With no secret, `DefaultAzureCredential` is used (managed identity, or `az login` locally). |
| `AZURE_SUBSCRIPTION_IDS` | all visible | Comma-separated subscription IDs to load |
| `TAG_VERTICAL`, `TAG_TENANT` | `vertical`, `tenant` | Tag keys behind the built-in vertical and tenant views |
| `EXPORT_LOCAL_DIR`, `EXPORT_BLOB_CONNECTION_STRING`, `EXPORT_BLOB_CONTAINER` | empty | Optional Cost Management export source |
| `HIKE_MIN_PCT` | `20` | Minimum percentage rise for a hike |
| `HIKE_MIN_ABS`, `HIKE_MIN_ABS_USD` | `50`, `50` | Minimum rise in billing currency and in USD |
| `ANTHROPIC_API_KEY`, `AGENT_MODEL` | empty, `claude-sonnet-5-5` | Cost agent |
| `DB_PATH` | `data/finops.db` | SQLite file; relative paths start at the repository root |
| `APP_ENV` | `development` | `production` requires authentication |
| `APP_USERNAME`, `APP_PASSWORD` | `finops`, empty | HTTP Basic credentials for UI and API |
| `AUTH_DISABLED` | `false` | Skip the password check because an upstream layer authenticates |
| `ALLOWED_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | CORS origins (only needed when the UI is served from elsewhere) |
| `HOST`, `PORT` | `127.0.0.1`, `8000` | Listen address; containers use `0.0.0.0` |
| `SCHEDULER_ENABLED` | `false` | Run the daily ingest inside the app |
| `SCHEDULE_UTC` | `08:30` | Daily ingest time, HH:MM UTC (08:30 UTC is 14:00 India time) |
| `BACKUP_DIR`, `BACKUP_KEEP` | empty, `7` | Back up the database after each ingest and keep this many |
| `STATIC_DIR` | auto | Folder holding the built dashboard |
| `LOG_LEVEL` | `INFO` | Python logging level |

## Operations
- **One instance only.** The in-app scheduler and SQLite assume a single running process. Do not scale out, and do not run the scheduler in more than one place.
- **Health and freshness.** `/healthz` is public and checks the database. `/api/status` (authenticated) returns the last loaded date and the scheduler state; alert if `last_data_date` is more than two days old.
- **First start.** If the data is behind, the scheduler runs a catch-up ingest on startup; a fresh install backfills 35 days.
- **Backups.** With `BACKUP_DIR` set, each ingest writes a consistent copy and prunes old ones. On App Service `/home` is network storage shared with the app, so also copy backups elsewhere. Restore by stopping the app and replacing the database file.
- **SQLite on a network share** works for one writer with this workload, but it is the weak point of the hosted options. If you outgrow it, move to a hosted database.
- **Upgrades.** Container: rebuild and redeploy (the volume keeps data). Zip: package and `az webapp deploy` again.
- **Logs.** Container and App Service capture stdout/stderr; locally see `logs\`.

## Security checklist
- Set a strong `APP_PASSWORD` and serve over HTTPS (App Service and most hosts terminate TLS; locally use a reverse proxy).
- Prefer a managed identity over a client secret. Store secrets in app settings or Key Vault, never in the image or repository.
- Grant only **Reader** and **Cost Management Reader**.
- The cost agent sends cost data to the Claude API; leave `ANTHROPIC_API_KEY` empty to disable it.

## Troubleshooting
| Symptom | Likely cause |
|---|---|
| App exits with `APP_ENV=production requires APP_PASSWORD` | Set `APP_PASSWORD` (or `AUTH_DISABLED=true` behind an authenticating proxy) |
| Dashboard shows "Unexpected end of JSON input" | The API is not running or not reachable from the dev server; start it, or use the single-process options |
| `/` redirects to `/docs` | The dashboard is not built; run `npm run build` or set `STATIC_DIR` |
| Azure calls fail with 403 | Missing Reader / Cost Management Reader role, or a role assignment that has not propagated yet (wait a few minutes) |
| Latest day looks low | Azure has not finalised it; it is corrected on the next daily run |
| ADF pipeline cost is empty for old days | Azure keeps run logs 45 days |
