from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from typing import Any, Literal

from fastapi import Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from . import advanced, config_store, owner_auth, weather
from .backends.base import Backend, BackendError
from .service import Limits, PoolService, RuleError, SequenceError, UnknownToggle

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

        return MockBackend(latency=float(os.environ.get("MOCK_LATENCY", "0")))
    from .backends.iaqualink import IAqualinkBackend

    return IAqualinkBackend.from_env()


def limits_from_env() -> Limits:
    def i(name: str, default: int) -> int:
        return int(os.environ.get(name, default))

    d = Limits()
    lim = Limits(
        spa_min=i("SPA_MIN", d.spa_min),
        spa_max=i("SPA_MAX", d.spa_max),
        pool_heat_min=i("POOL_HEAT_MIN", d.pool_heat_min),
        pool_heat_max=i("POOL_HEAT_MAX", d.pool_heat_max),
        pool_chill_max=i("POOL_CHILL_MAX", d.pool_chill_max),
        min_spread=i("POOL_MIN_SPREAD", d.min_spread),
        # Unset: the default, but never below POOL_HEAT_MAX (older setups).
        pool_high_heat_max=i("POOL_HIGH_HEAT_MAX",
                             max(d.pool_high_heat_max, i("POOL_HEAT_MAX", d.pool_heat_max))),
    )
    # Fail fast: inverted limits would make every set point request fail, and a
    # negative spread would let chill drop below heat. (Saved settings, when there
    # are any, replace these; they are checked by the same rules on save.)
    problems = config_store.limit_problems(lim, {
        "spa_min": "SPA_MIN", "spa_max": "SPA_MAX", "pool_heat_min": "POOL_HEAT_MIN",
        "pool_heat_max": "POOL_HEAT_MAX", "pool_chill_max": "POOL_CHILL_MAX",
        "min_spread": "POOL_MIN_SPREAD", "pool_high_heat_max": "POOL_HIGH_HEAT_MAX"})
    if not config_store.PANEL_MIN <= lim.pool_high_heat_max <= config_store.PANEL_MAX:
        problems.append(f"POOL_HIGH_HEAT_MAX outside {config_store.PANEL_MIN}..{config_store.PANEL_MAX}")
    if problems:
        raise SystemExit("invalid limits: " + "; ".join(problems))
    return lim


def create_app(service: PoolService | None = None, owner: owner_auth.OwnerGate | None = None) -> FastAPI:
    gate = owner or owner_auth.OwnerGate.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        limits = None if service else limits_from_env()
        svc = service or PoolService(
            make_backend(), limits, float(os.environ.get("POLL_SECONDS", "15")),
            config=config_store.ConfigStore.from_env(limits),
            idle_seconds=float(os.environ.get("IDLE_SECONDS", "60")),
            cover_hint=os.environ.get("POOL_COVER_HINT", "1").strip().lower() not in ("0", "false", "no", "off"),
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
            raise HTTPException(409, str(exc)) from exc
        except SequenceError as exc:
            # Already generic (which step stopped); the cause is in the log.
            raise HTTPException(502, str(exc)) from exc
        except BackendError as exc:
            log.warning("controller error: %s", exc)
            raise HTTPException(502, f"Couldn't reach the pool: {exc}") from exc

    def svc() -> PoolService:
        return app.state.svc

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/api/state")
    async def state(request: Request):
        # Only whether the owner section exists and is unlocked; no controls here.
        return {**await svc().viewer_state(), "advanced": gate.status(request)}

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

    @app.post("/api/spa/bubbles")
    async def bubbles(body: OnOff):
        return await call(svc().set_bubbles(body.on))

    @app.post("/api/pool/setpoints")
    async def pool_setpoints(body: PoolSet):
        return await call(svc().set_pool_setpoints(body.heat_set, body.chill_set))

    @app.post("/api/pool/spillover")
    async def spillover(body: OnOff):
        return await call(svc().set_spillover(body.on))

    @app.post("/api/pool/water_features")
    async def water_features(body: OnOff):
        return await call(svc().set_water_features(body.on))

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
        version = body.get("version") if isinstance(body, dict) else None
        if type(version) is not int:
            raise HTTPException(422, "version: required (the version of the settings being edited)")
        if version != current.version:
            raise HTTPException(409, config_store.STALE_DETAIL)
        try:
            cfg = config_store.check_document(config_store.parse(body))
            s.check_config_devices(cfg)
        except config_store.ConfigInvalid as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            saved = s.config.save(cfg, version)
        except config_store.StaleVersion as exc:
            raise HTTPException(409, str(exc)) from exc
        except config_store.StorageUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        log.info("settings saved (version %d) by owner from %s", saved.version, gate.client_id(request))
        return {**config_store.public(saved), "warnings": s.toggle_warnings(saved)}

    @app.post("/api/config/reset", dependencies=owner_write)
    async def reset_config(request: Request):
        s = svc()
        try:
            s.config.reset()
        except config_store.StorageUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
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
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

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
