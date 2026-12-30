from __future__ import annotations

import hashlib
import logging
import os
import re
from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path

from typing import Any, Literal

from fastapi import Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from . import advanced, config_store, metrics, owner_auth, weather
from .history import History, HistoryUnavailable
from .backends.base import Backend, BackendError
from .service import PoolService, RuleError, SequenceError, UnknownToggle

STATIC = Path(__file__).parent / "static"
log = logging.getLogger(__name__)


class Mode(BaseModel):
    mode: str

class OnOff(BaseModel):
    on: bool

class ToggleReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=30)
    on: StrictBool

class TempControl(BaseModel):
    model_config = ConfigDict(extra="forbid")
    setting: str = Field(min_length=1, max_length=20)
    # The mode the guest was looking at; refused if the panel is in the other one.
    mode: Literal["pool", "spa"] | None = None

class Simulate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cover: Literal["open", "partially_open", "closed"] | None = None
    air_temp: StrictInt | None = Field(default=None, ge=-20, le=120)

class Color(BaseModel):
    color: str

class SpaSet(BaseModel):
    set_temp: int = Field(ge=32, le=120)

class PoolSet(BaseModel):
    heat_set: int = Field(ge=32, le=120)
    chill_set: int | None = Field(default=None, ge=32, le=120)


def make_backend() -> Backend:
    kind = os.environ.get("JANDY_BACKEND", "iaqualink")
    if kind == "mock":
        from .backends.mock import MockBackend

        return MockBackend(latency=float(os.environ.get("MOCK_LATENCY", "0")),
                           pool=os.environ.get("MOCK_POOL") or "full")
    from .backends.iaqualink import IAqualinkBackend

    return IAqualinkBackend.from_env()


# Settings that used to be environment variables. They live in the page's Settings now.
REMOVED_ENV = re.compile(r"SPA_(MIN|MAX)|POOL_(HEAT_MIN|HEAT_MAX|HIGH_HEAT_MAX|CHILL_MAX|MIN_SPREAD|COVER_HINT)"
                         r"|WEATHER_(ZIP|COUNTRY|LAT|LON|LABEL|TZ)|JANDY_[A-Z_]+_DEVICE")


def warn_removed_env(environ: Mapping[str, str] = os.environ) -> list[str]:
    """Say so when a variable that no longer does anything is still set: an old limit
    silently ignored is the kind of surprise nobody notices until the water is hot."""
    found = sorted(k for k, v in environ.items() if v and REMOVED_ENV.fullmatch(k))
    if found:
        log.warning("ignoring %s: these moved to Settings in the page", ", ".join(found))
    return found


def versioned_index() -> str:
    """index.html with each script's and stylesheet's content hash in its address. A proxy
    in front may replace our Cache-Control (Cloudflare turns it into 4 hours by default),
    and a browser would then run an old app.js with a new page after an update."""
    def add(m: re.Match[str]) -> str:
        digest = hashlib.sha256((STATIC / m[1]).read_bytes()).hexdigest()[:12]
        return f'"/static/{m[1]}?v={digest}"'
    return re.sub(r'"/static/([^"?]+\.(?:js|css))"', add, (STATIC / "index.html").read_text("utf-8"))


def create_app(service: PoolService | None = None, owner: owner_auth.OwnerGate | None = None,
               history: History | None = None) -> FastAPI:
    gate = owner or owner_auth.OwnerGate.from_env()
    past = history or History.from_env()
    page = versioned_index()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if service is None:
            warn_removed_env()
        svc = service or PoolService(
            make_backend(), poll_seconds=float(os.environ.get("POLL_SECONDS", "15")),
            config=config_store.ConfigStore.from_env(),
            idle_seconds=float(os.environ.get("IDLE_SECONDS", "60")),
            # Empty ("IDLE_POLL_SECONDS=" to switch it off) means 0.
            idle_poll_seconds=float(os.environ.get("IDLE_POLL_SECONDS", "300") or "0"),
        )
        app.state.svc = svc
        await svc.start()
        yield
        await svc.close()

    # No /openapi.json: it would list every owner route and its body for anyone.
    app = FastAPI(title="Pool & Spa", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    async def call(coro):
        try:
            return await coro
        except UnknownToggle as exc:
            raise HTTPException(404, str(exc)) from exc
        except RuleError as exc:
            raise HTTPException(409, svc().spa_text(str(exc))) from exc
        except SequenceError as exc:
            # Already generic (which step stopped); the cause is in the log.
            raise HTTPException(502, svc().spa_text(str(exc))) from exc
        except BackendError as exc:
            log.warning("controller error: %s", exc)
            raise HTTPException(502, f"Couldn't reach the pool: {exc}") from exc

    def svc() -> PoolService:
        return app.state.svc

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/metrics")
    async def prometheus_metrics():
        # Not a viewer: a scraper must not keep the fast poll running. It does keep
        # the slow idle poll (IDLE_POLL_SECONDS) going, so the history has no gaps.
        svc().note_scrape()
        return Response(metrics.render(svc()), media_type=metrics.CONTENT_TYPE)

    @app.get("/api/state")
    async def state(request: Request):
        # Only whether the owner section exists and is unlocked; no controls here.
        return {**await svc().viewer_state(), "advanced": gate.status(request), "history": past.enabled}

    @app.get("/api/history")
    async def get_history(response: Response, range: Literal["day", "week"] = "day"):
        response.headers["Cache-Control"] = "no-store"
        if not past.enabled:
            raise HTTPException(404, "No temperature history: PROMETHEUS_URL is not set")
        unit = svc().known_unit
        if unit is None:
            # Nothing read from the pool yet, so whether it's a °F or °C pool isn't known.
            raise HTTPException(503, "The temperature history isn't available right now")
        try:
            return await past.get(range, "C" if unit == "C" else "F")
        except HistoryUnavailable as exc:
            raise HTTPException(503, "The temperature history isn't available right now") from exc

    @app.post("/api/mode")
    async def mode(body: Mode):
        return await call(svc().set_mode(body.mode))

    @app.post("/api/light")
    async def light(body: OnOff):
        return await call(svc().set_light(body.on))

    @app.post("/api/light/color")
    async def light_color(body: Color):
        return await call(svc().set_light_color(body.color))

    @app.post("/api/spa/setpoint")
    async def spa_setpoint(body: SpaSet):
        return await call(svc().set_spa_setpoint(body.set_temp))

    @app.post("/api/pool/setpoints")
    async def pool_setpoints(body: PoolSet):
        return await call(svc().set_pool_setpoints(body.heat_set, body.chill_set))

    @app.post("/api/temp_control")
    async def temp_control(body: TempControl):
        return await call(svc().set_temp_control(body.setting, body.mode))

    # Takes no input, so nothing else would stop another site's form from posting it.
    @app.post("/api/temp_control/stop_cold_maintain", dependencies=[Depends(owner_auth.same_origin)])
    async def stop_cold_maintain():
        return await call(svc().stop_cold_maintain())

    @app.post("/api/toggle")
    async def toggle(body: ToggleReq):
        return await call(svc().set_toggle(body.id, body.on))

    # ---- settings (GET is public: the page needs it to render) ---------------------

    def no_store(response: Response) -> None:
        response.headers["Cache-Control"] = "no-store"

    owner_write = [Depends(owner_auth.same_origin), Depends(gate.require_owner), Depends(no_store)]

    @app.get("/api/config", dependencies=[Depends(no_store)])
    async def get_config(request: Request):
        doc = config_store.public(svc().app_config())
        if not (gate.enabled and gate.unlocked(request)):
            # The weather location is the house's location: owners only. A copy
            # marked redacted can't be saved back (see put_config).
            doc["weather"] = {"label": doc["weather"].get("label", "")}
            doc["redacted"] = True
        return doc

    @app.put("/api/config", dependencies=owner_write)
    async def put_config(request: Request, body: Any = Body(...)):
        s = svc()
        current = s.app_config()
        if isinstance(body, dict) and body.get("redacted"):
            # Edited from the guest copy (no weather location): saving it would
            # wipe the location.
            raise HTTPException(409, "Settings were loaded before unlocking; reload them")
        if isinstance(body, dict) and "equipment" not in body:
            # A page from before it existed: saving that would forget the owner's answers.
            raise HTTPException(409, "This page is out of date; reload it")
        version = body.get("version") if isinstance(body, dict) else None
        if type(version) is not int:
            raise HTTPException(422, "version: required (the version of the settings being edited)")
        if version != current.version:
            raise HTTPException(409, config_store.STALE_DETAIL)
        try:
            cfg = config_store.parse(body)
            # Until the panel has answered, any of it may be there: all rules count.
            seen = s.updated_at is not None
            cfg = config_store.check_document(
                cfg, chill=(s.detected.chill or not seen) and cfg.equipment.chiller is not False,
                two_heaters=(s.detected.heat_pump or not seen) and cfg.equipment.heater)
            s.check_config_devices(cfg)
        except config_store.ConfigInvalid as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            saved = s.config.save(cfg, version)
        except config_store.StaleVersion as exc:
            raise HTTPException(409, str(exc)) from exc
        except config_store.StorageUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        s.config_changed()
        log.info("settings saved (version %d) by owner from %s", saved.version, gate.client_id(request))
        return {**config_store.public(saved), "warnings": s.toggle_warnings(saved)}

    @app.post("/api/config/reset", dependencies=owner_write)
    async def reset_config(request: Request):
        s = svc()
        try:
            s.config.reset()
        except config_store.StorageUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        s.config_changed()
        log.info("settings reset to defaults by owner from %s", gate.client_id(request))
        return config_store.public(s.app_config())

    @app.post("/api/simulator", dependencies=owner_write)
    async def simulator(body: Simulate):
        # Only the mock backend has one; on a real pool this doesn't exist.
        if not svc().has_simulator:
            raise HTTPException(404, "Not a simulated pool")
        return await call(svc().simulate(body.cover, body.air_temp))

    @app.get("/sw.js")
    async def service_worker():
        # Served from the root so its scope covers the whole app (needed to install
        # it to the home screen). It caches nothing.
        return FileResponse(STATIC / "sw.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/")
    async def index():
        return HTMLResponse(page, headers={"Cache-Control": "no-cache"})

    app.include_router(weather.router)
    # Owner-only Advanced controls (unlock/lock first: they don't need a session).
    app.include_router(owner_auth.router(gate))
    app.include_router(advanced.router(svc, gate.require_owner, call, owner_auth.same_origin))
    @app.middleware("http")
    async def revalidate_static(request, call_next):
        # Make browsers revalidate (ETag) every time, so a new index.html is never
        # paired with an old cached app.js after an update.
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="static")
    return app


logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
# httpx logs every request URL at INFO; iAqualink URLs carry the session ID.
logging.getLogger("httpx").setLevel(logging.WARNING)
app = create_app()
