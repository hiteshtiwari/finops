import base64
import binascii
import logging
import secrets
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import adf_costs, agent, analytics, config, db, scheduler

logging.basicConfig(level=config.LOG_LEVEL, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("finops.api")

PUBLIC_PATHS = {"/healthz"}  # probes must work without credentials


def _auth_required() -> bool:
    return bool(config.APP_PASSWORD) and not config.AUTH_DISABLED


@asynccontextmanager
async def lifespan(_: FastAPI):
    if config.APP_ENV == "production" and not _auth_required() and not config.AUTH_DISABLED:
        raise RuntimeError("APP_ENV=production requires APP_PASSWORD (or AUTH_DISABLED=true if an "
                           "upstream such as App Service Easy Auth already authenticates users)")
    if config.AUTH_DISABLED:
        log.warning("authentication is DISABLED; make sure something in front of this app authenticates")
    stop = None
    if config.SCHEDULER_ENABLED:
        _, stop = scheduler.start()
    try:
        yield
    finally:
        if stop:
            stop.set()


app = FastAPI(title="finOps API", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=config.ALLOWED_ORIGINS,
                   allow_methods=["GET", "POST"], allow_headers=["*"])


@app.middleware("http")
async def security(request: Request, call_next):
    """HTTP Basic auth (when APP_PASSWORD is set) plus basic hardening headers."""
    if _auth_required() and request.url.path not in PUBLIC_PATHS and request.method != "OPTIONS":
        if not _credentials_ok(request.headers.get("authorization", "")):
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="finOps"'})
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


def _credentials_ok(header: str) -> bool:
    if not header.lower().startswith("basic "):
        return False
    try:
        user, _, password = base64.b64decode(header[6:].strip(), validate=True).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return False
    # compare_digest on both so a wrong user is not distinguishable by timing
    ok_user = secrets.compare_digest(user.encode(), config.APP_USERNAME.encode())
    ok_pass = secrets.compare_digest(password.encode(), config.APP_PASSWORD.encode())
    return ok_user and ok_pass


def _filters(vertical, tenant, subscription_name, service, tag=()):
    f = {"vertical": vertical, "tenant": tenant,
         "subscription_name": subscription_name, "service": service}
    for t in tag or ():  # repeated "Key=value"
        k, _, v = t.partition("=")
        if k and v:
            f[f"tag:{k}"] = v
    return f


def _guard(fn, *a, **k):
    try:
        return fn(*a, **k)
    except ValueError as e:  # bad dimension / currency / granularity from the caller
        raise HTTPException(400, str(e)) from e


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


@app.get("/healthz", include_in_schema=False)
def healthz():
    with db.connect() as con:
        con.execute("SELECT 1")
    return {"status": "ok"}


@app.get("/api/status")
def status():
    """Data freshness and scheduler state, for monitoring."""
    with db.connect() as con:
        last = con.execute("SELECT MAX(date) FROM cost_daily").fetchone()[0]
    return {"last_data_date": last, "scheduler": scheduler.state, "env": config.APP_ENV}


@app.get("/api/dimensions")
def dimensions():
    return analytics.dimension_values()


@app.get("/api/timeseries")
def timeseries(start: str | None = None, end: str | None = None, group_by: str | None = None,
               vertical: str | None = None, tenant: str | None = None,
               subscription_name: str | None = None, service: str | None = None,
               tag: list[str] = Query([]), currency: str = "local", granularity: str = "day"):
    return _guard(analytics.timeseries, start, end, group_by,
                  _filters(vertical, tenant, subscription_name, service, tag), currency=currency,
                  granularity=granularity)


@app.get("/api/breakdown")
def breakdown(group_by: str, start: str | None = None, end: str | None = None,
              vertical: str | None = None, tenant: str | None = None,
              subscription_name: str | None = None, service: str | None = None,
              tag: list[str] = Query([]), currency: str = "local"):
    return _guard(analytics.breakdown, group_by, start, end,
                  _filters(vertical, tenant, subscription_name, service, tag), currency=currency)


@app.get("/api/compare")
def compare(group_by: str, a_start: str, a_end: str, b_start: str, b_end: str,
            vertical: str | None = None, tenant: str | None = None,
            subscription_name: str | None = None, service: str | None = None,
            tag: list[str] = Query([]), currency: str = "local"):
    return _guard(analytics.compare_periods, group_by, a_start, a_end, b_start, b_end,
                  _filters(vertical, tenant, subscription_name, service, tag), currency=currency)


@app.get("/api/hikes")
def hikes(group_by: list[str] = Query(["vertical", "service"]), as_of: str | None = None,
          min_pct: float | None = None, min_abs: float | None = None,
          vertical: str | None = None, tenant: str | None = None,
          subscription_name: str | None = None, service: str | None = None,
          tag: list[str] = Query([]), currency: str = "local"):
    return _guard(analytics.detect_hikes, group_by,
                  _filters(vertical, tenant, subscription_name, service, tag), as_of, min_pct, min_abs,
                  currency=currency)


@app.get("/api/adf/breakdown")
def adf_breakdown(group_by: str = "pipeline", start: str | None = None, end: str | None = None,
                  currency: str = "local"):
    return _guard(adf_costs.breakdown, group_by, start, end, currency)


@app.get("/api/adf/daily")
def adf_daily(group_by: str = "pipeline", start: str | None = None, end: str | None = None,
              currency: str = "local"):
    return _guard(adf_costs.daily, group_by, start, end, currency)


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=8000)


class ChatIn(BaseModel):
    messages: list[Message] = Field(min_length=1, max_length=40)


@app.post("/api/agent/chat")
def chat(body: ChatIn):
    try:
        return {"reply": agent.chat([m.model_dump() for m in body.messages])}
    except RuntimeError as e:  # e.g. ANTHROPIC_API_KEY not configured
        raise HTTPException(503, str(e)) from e
    except Exception:  # noqa: BLE001 - upstream model/API failure
        log.exception("agent call failed")
        raise HTTPException(502, "The cost agent is unavailable right now") from None


# Serve the built dashboard from the same origin when it exists (Docker / Web App / `finops.cli serve`).
if config.STATIC_DIR:
    app.mount("/", StaticFiles(directory=config.STATIC_DIR, html=True), name="ui")
else:
    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/docs")
