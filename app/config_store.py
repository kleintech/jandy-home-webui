"""Runtime app configuration: what the pool has, what guests see, their limits, the Hot
Tub On/Off sequences, the guest toggles and the weather location.

The document (see `AppConfig`) is edited by the owner through `PUT /api/config` (the
setup wizard and the Settings page both write it) and kept as JSON at `CONFIG_PATH`
(default /data/config.json). With no saved file the app runs on defaults built from
what the panel reports (see `Detected`). None of it can be set from the environment.

- Saves are atomic (temp file in the same directory, fsync, rename, fsync the
  directory), so a crash or power cut leaves either the old file or the new one.
- A missing, unreadable or invalid file is logged and the defaults are used; it
  never stops the app.
- Every saved document carries a `version`; a save names the version it edited and
  is refused (409) when that is no longer current (optimistic concurrency).

Validation is in two layers: the pydantic models check shape and types, and
`check_document` checks the house rules (ranges, unique ids, conflicts, step
counts). Whether a device key exists on the panel is checked by the service
(`PoolService.check_config_devices`), which knows the panel.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError, model_validator

log = logging.getLogger(__name__)

DEFAULT_PATH = "/data/config.json"
SCHEMA = 1
# The panel's own set point range; guest limits must fit inside it.
PANEL_MIN, PANEL_MAX = 34, 104
MAX_STEPS = 12
MAX_TOGGLES = 20
TOGGLE_ID = re.compile(r"[a-z0-9_]{1,30}")
KEY_RE = r"^[A-Za-z0-9_]{1,40}$"

STALE_DETAIL = "Settings changed elsewhere; reload"
STORAGE_DETAIL = "Settings storage isn't available"


@dataclass(frozen=True)
class Limits:
    spa_min: int = 80
    spa_max: int = 103
    # Heat is the LOW pool set point (heat below it), chill the HIGH one (cool above it),
    # and chill must stay at least min_spread above heat.
    pool_heat_min: int = 75
    pool_heat_max: int = 92
    pool_chill_max: int = 92
    min_spread: int = 5
    # Pools with both a heat pump and a heater only: the highest pool heat set point in
    # High Heat (the heater); pool_heat_max then applies in Maintain (the heat pump).
    # With a single heat source pool_heat_max is the only cap. pool_chill_max and
    # min_spread only matter with a chiller.
    pool_high_heat_max: int = 99


class ConfigInvalid(ValueError):
    """The document breaks a rule (HTTP 422); the message names the field."""


class StaleVersion(Exception):
    """The edit was based on an older version (HTTP 409)."""


class StorageUnavailable(Exception):
    """CONFIG_PATH can't be written (HTTP 503)."""


@dataclass(frozen=True)
class Detected:
    """What the last good panel refresh says the pool has. The defaults are for a panel
    that hasn't answered yet."""

    spa: bool = True
    heater: bool = True
    heat_pump: bool = False
    chill: bool = False
    cover: bool = False
    # (key, label, kind) of the aux circuits and OneTouch scenes somebody has named.
    circuits: tuple[tuple[str, str, str], ...] = ()


class _M(BaseModel):
    # Unknown fields are ignored rather than refused, so a newer page talking to an
    # older server (or the reverse) doesn't fail on a field one side doesn't know.
    model_config = ConfigDict(extra="ignore")


class MainPage(_M):
    weather: StrictBool = True
    weather_chart: StrictBool = True
    temps: StrictBool = True
    history: StrictBool = True
    mode_switch: StrictBool = True
    light: StrictBool = True
    light_color: StrictBool = True
    setpoints: StrictBool = True
    toggles: StrictBool = True


class LimitsDoc(_M):
    spa_min: StrictInt
    spa_max: StrictInt
    pool_heat_min: StrictInt
    pool_heat_max: StrictInt
    pool_chill_max: StrictInt
    min_spread: StrictInt
    # Settings saved before High Heat existed have no value: they get the default,
    # raised to their own pool_heat_max so they still pass the rules and load.
    pool_high_heat_max: StrictInt = Limits.pool_high_heat_max

    @model_validator(mode="before")
    @classmethod
    def _old_docs(cls, data: Any) -> Any:
        if isinstance(data, dict) and "pool_high_heat_max" not in data:
            hm = data.get("pool_heat_max")
            if isinstance(hm, int) and not isinstance(hm, bool) and hm > Limits.pool_high_heat_max:
                data = {**data, "pool_high_heat_max": hm}
        return data

    def to_limits(self) -> Limits:
        return Limits(**self.model_dump())


class EquipmentDoc(_M):
    """What the pool has, where the panel can't tell or the owner knows better."""

    # Off hides the hot tub even if the panel has spa equipment. On does nothing on a
    # panel that reports pool only.
    spa: StrictBool = True
    # A heater (usually gas) on the panel's Pool Heater / Spa Heater output.
    heater: StrictBool = True
    # The heat pump can also cool the pool. None: nobody has said, go by whether the panel
    # reports a chill set point. Yes does nothing until the panel reports one.
    chiller: StrictBool | None = None
    # The light guests control; None = the first one the panel reports.
    light: str | None = Field(default=None, pattern=KEY_RE)
    setup_done: StrictBool = True
    # What guests and Settings call the hot tub.
    spa_name: Literal["Hot Tub", "Spa"] = "Hot Tub"


class TempControlDoc(_M):
    # Off: guests can't use the heater (High Heat) for the pool. Heating the hot tub
    # and the owner's Advanced controls aren't affected.
    pool_high_heat: StrictBool = True


class SwitchStep(_M):
    action: Literal["switch"]
    key: str = Field(pattern=KEY_RE)
    on: StrictBool


class SceneStep(_M):
    action: Literal["scene"]
    key: str = Field(pattern=KEY_RE)
    on: StrictBool


class LightStep(_M):
    action: Literal["light"]
    key: str = Field(pattern=KEY_RE)
    on: StrictBool = True
    effect: str | None = Field(default=None, min_length=1, max_length=40)


class SpaMaxStep(_M):
    action: Literal["spa_setpoint_max"]
    value: StrictInt


Step = Annotated[SwitchStep | SceneStep | LightStep | SpaMaxStep, Field(discriminator="action")]


class GuestToggle(_M):
    id: str
    key: str = Field(pattern=KEY_RE)
    label: str
    modes: list[Literal["pool", "spa"]]
    conflicts: list[str] = Field(default_factory=list)
    # Can't be turned on while the panel reports the pool cover closed or partly open.
    # None: nobody has said (settings from before this existed, or an API client that
    # left it out); ConfigStore.current() then goes by the names, see cover_locked().
    lock_when_covered: StrictBool | None = None


class WeatherDoc(_M):
    zip: str | None = None
    country: str = "us"
    lat: float | None = None
    lon: float | None = None
    label: str = ""


class AppConfig(_M):
    version: StrictInt = 0
    equipment: EquipmentDoc = Field(default_factory=EquipmentDoc)
    main_page: MainPage = Field(default_factory=MainPage)
    limits: LimitsDoc
    temp_control: TempControlDoc = Field(default_factory=TempControlDoc)
    hot_tub_on: list[Step]
    hot_tub_off: list[Step]
    guest_toggles: list[GuestToggle]
    weather: WeatherDoc

    def toggle(self, tid: str) -> GuestToggle | None:
        return next((t for t in self.guest_toggles if t.id == tid), None)


# ---- validation ---------------------------------------------------------------------

STEP_TAGS = ("switch", "scene", "light", "spa_setpoint_max")


def _loc(loc: tuple) -> str:
    # Drop the union tag pydantic puts after a step index: hot_tub_on.0.switch.key
    out = [str(x) for i, x in enumerate(loc)
           if not (i == 2 and loc[0] in ("hot_tub_on", "hot_tub_off") and x in STEP_TAGS)]
    return ".".join(out) or "body"


def parse(data: Any) -> AppConfig:
    """Shape/type validation; ConfigInvalid names the first bad field."""
    if not isinstance(data, dict):
        raise ConfigInvalid("settings must be a JSON object")
    try:
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        err = exc.errors()[0]
        raise ConfigInvalid(f"{_loc(err['loc'])}: {err['msg']}") from None


def limit_problems(lim: Limits, *, chill: bool = True, two_heaters: bool = True) -> list[str]:
    """Consistency rules for guest limits. The chill rule only counts with a chiller and
    the High Heat one only with both a heat pump and a heater: those limits aren't used
    (or shown to the owner) otherwise."""
    n = {k: f"limits.{k}" for k in ("spa_min", "spa_max", "pool_heat_min", "pool_heat_max",
                                    "pool_chill_max", "min_spread", "pool_high_heat_max")}
    return [
        msg for bad, msg in [
            (lim.spa_min > lim.spa_max, f"{n['spa_min']} > {n['spa_max']}"),
            # At least 1: with 0, heat and chill could meet and the heat pump would
            # heat and chill against itself.
            (lim.min_spread < 1, f"{n['min_spread']} < 1"),
            (lim.pool_heat_min > lim.pool_heat_max, f"{n['pool_heat_min']} > {n['pool_heat_max']}"),
            (chill and lim.pool_heat_min + lim.min_spread > lim.pool_chill_max,
             f"{n['pool_heat_min']} + {n['min_spread']} > {n['pool_chill_max']}"),
            (two_heaters and lim.pool_high_heat_max < lim.pool_heat_max,
             f"{n['pool_high_heat_max']} < {n['pool_heat_max']}"),
        ] if bad
    ]


def check_document(cfg: AppConfig, *, chill: bool = True, two_heaters: bool = True) -> AppConfig:
    """House rules on a parsed document (`chill`, `two_heaters`: see limit_problems).
    Returns it with conflicts made symmetric."""
    lim = cfg.limits
    for name in ("spa_min", "spa_max", "pool_heat_min", "pool_heat_max", "pool_chill_max",
                 "pool_high_heat_max"):
        v = getattr(lim, name)
        if not PANEL_MIN <= v <= PANEL_MAX:
            raise ConfigInvalid(f"limits.{name}: must be between {PANEL_MIN} and {PANEL_MAX}")
    if not 1 <= lim.min_spread <= PANEL_MAX - PANEL_MIN:
        raise ConfigInvalid(f"limits.min_spread: must be between 1 and {PANEL_MAX - PANEL_MIN}")
    problems = limit_problems(lim.to_limits(), chill=chill, two_heaters=two_heaters)
    if problems:
        raise ConfigInvalid("; ".join(problems))

    for seq in ("hot_tub_on", "hot_tub_off"):
        steps = getattr(cfg, seq)
        if len(steps) > MAX_STEPS:
            raise ConfigInvalid(f"{seq}: at most {MAX_STEPS} steps")
        for i, s in enumerate(steps):
            where = f"{seq}.{i}"
            if isinstance(s, SpaMaxStep) and not PANEL_MIN <= s.value <= PANEL_MAX:
                raise ConfigInvalid(f"{where}.value: must be between {PANEL_MIN} and {PANEL_MAX}")
            if isinstance(s, LightStep) and not s.on and s.effect is not None:
                raise ConfigInvalid(f"{where}.effect: can't set an effect while turning the light off")
            if isinstance(s, SceneStep) and not re.fullmatch(r"onetouch_\d{1,2}", s.key):
                raise ConfigInvalid(f"{where}.key: a scene step needs a OneTouch key (onetouch_N)")

    toggles = cfg.guest_toggles
    if len(toggles) > MAX_TOGGLES:
        raise ConfigInvalid(f"guest_toggles: at most {MAX_TOGGLES}")
    ids: set[str] = set()
    for i, t in enumerate(toggles):
        where = f"guest_toggles.{i}"
        if not TOGGLE_ID.fullmatch(t.id):
            raise ConfigInvalid(f"{where}.id: use 1-30 lowercase letters, digits or _")
        if t.id in ids:
            raise ConfigInvalid(f"{where}.id: duplicate id {t.id!r}")
        ids.add(t.id)
        label = " ".join(t.label.split())
        if not 1 <= len(label) <= 30:
            raise ConfigInvalid(f"{where}.label: 1-30 characters")
        t.label = label
        if not t.modes:
            raise ConfigInvalid(f"{where}.modes: pick pool, spa or both")
        t.modes = [m for m in ("pool", "spa") if m in t.modes]
    for i, t in enumerate(toggles):
        for c in t.conflicts:
            if c not in ids:
                raise ConfigInvalid(f"guest_toggles.{i}.conflicts: no toggle with id {c!r}")
            if c == t.id:
                raise ConfigInvalid(f"guest_toggles.{i}.conflicts: a toggle can't conflict with itself")
    # Symmetric: if A blocks B, B blocks A.
    pairs = {(t.id, c) for t in toggles for c in t.conflicts}
    for t in toggles:
        t.conflicts = [o.id for o in toggles if (t.id, o.id) in pairs or (o.id, t.id) in pairs]

    w = cfg.weather
    w.zip = (w.zip or "").strip() or None
    w.label = " ".join(w.label.split())
    w.country = (w.country or "us").strip().lower()
    if w.zip is not None and not re.fullmatch(r"[A-Za-z0-9 -]{2,10}", w.zip):
        raise ConfigInvalid("weather.zip: 2-10 letters, digits, spaces or dashes")
    if not re.fullmatch(r"[a-z]{2}", w.country):
        raise ConfigInvalid("weather.country: a two-letter country code")
    if len(w.label) > 40:
        raise ConfigInvalid("weather.label: at most 40 characters")
    if (w.lat is None) != (w.lon is None):
        raise ConfigInvalid("weather.lat: set both lat and lon, or neither")
    if w.lat is not None and not (-90 <= w.lat <= 90 and -180 <= w.lon <= 180):
        raise ConfigInvalid("weather.lat: latitude -90..90 and longitude -180..180")
    return cfg


# ---- defaults -----------------------------------------------------------------------

# What a circuit is for, from the name its owner gave it on the panel. Only a clear name
# counts: every panel is wired differently, so a position (aux_2) says nothing, and
# guessing wrong would hand guests somebody's pool cleaner. First match wins ("Deck
# Jets" and "Bubblers" are water features, not spa jets).
CIRCUIT_USES = [
    ("spillover", re.compile(r"spill", re.I)),
    ("water_features", re.compile(
        r"w(a)?te?r ?(fall|feat|ftr)|fountain|sheer|deck ?jet|bubbler|laminar|scupper|cascade|grotto|rain ?curtain",
        re.I)),
    ("bubbles", re.compile(r"blower|bubble|\bjets?\b", re.I)),
]
COVER_LOCKED_USES = ("spillover", "water_features")
# Equipment that shares a name with the water it serves ("Waterfall Pump", "Jet Vac",
# "Grotto Light"): never offered to guests without the owner asking.
NOT_FOR_GUESTS = re.compile(
    r"pump|pmp|heat|htr|clean|vac|sweep|robot|polaris|leaf|light|lite|lamp|\bled\b|valve|vlv|boost|fill|drain|"
    r"salt|chlor|filter|\boff\b", re.I)
# The only scene suggested: one whose whole name is the spillover, not "Spillover Party".
SPILL_SCENE = re.compile(r"(pool |spa )?spill ?(over|way)?( on)?", re.I)


def circuit_use(label: str) -> str | None:
    return next((use for use, rx in CIRCUIT_USES if rx.search(label)), None)


def cover_locked(t: GuestToggle, det: Detected) -> bool:
    """The cover lock of a toggle that has none saved. Before the lock was a setting it
    followed the Spillover and Water Features circuits, whatever the toggle was called,
    so the panel's name for the circuit counts too. Until the panel has answered,
    locked."""
    if t.lock_when_covered is not None:
        return t.lock_when_covered
    if t.id in COVER_LOCKED_USES or not det.circuits:
        return True
    names = [t.label, *(label for key, label, _ in det.circuits if key == t.key)]
    return any(circuit_use(n) in COVER_LOCKED_USES for n in names)


def suggest_toggles(det: Detected) -> list[dict[str, Any]]:
    """Guest toggles for the circuits whose panel name says what they are."""
    out: list[dict[str, Any]] = []
    for want in ("bubbles", "spillover", "water_features"):
        for key, label, kind in det.circuits:
            # A OneTouch scene can switch pumps and heaters; only one named for the
            # spillover is taken to be just that.
            if circuit_use(label) != want or NOT_FOR_GUESTS.search(label):
                continue
            if kind == "scene" and not SPILL_SCENE.fullmatch(label.strip()):
                continue
            if want == "bubbles" and not det.spa:
                continue
            same = sum(t["use"] == want for t in out)
            if same and want != "water_features":
                continue  # one is clear, two is a guess
            out.append({
                "use": want, "key": key, "id": f"{want}_{same + 1}" if same else want,
                # Spillover and blowers have a name guests know; a water feature has
                # only the one on the panel.
                "label": {"bubbles": "Bubbles", "spillover": "Spillover"}.get(want, label[:30].strip()),
                "modes": ["spa"] if want == "bubbles" else ["pool"],
                "lock_when_covered": want in COVER_LOCKED_USES,
            })
    # Spillover and the water features share the pump's flow: not both at once.
    for t in out:
        other = {"spillover": "water_features", "water_features": "spillover"}.get(t["use"])
        t["conflicts"] = [o["id"] for o in out if o["use"] == other]
    return [{k: v for k, v in t.items() if k != "use"} for t in out][:MAX_TOGGLES]


def build_defaults(limits: Limits, det: Detected) -> AppConfig:
    """Settings for a pool nobody has set up yet, from what the panel reports."""

    def switch(key: str, on: bool) -> dict[str, Any]:
        return {"action": "switch", "key": key, "on": on}

    return AppConfig.model_validate({
        "version": 0,
        "equipment": {"spa": True, "heater": det.heater, "light": None, "setup_done": False},
        "main_page": {},
        "limits": asdict(limits),
        # The heater step is skipped on a pool without one (PoolService.set_mode).
        "hot_tub_on": [
            # Pump first: spa mode moves the valves, and the heater needs flow.
            switch("pool_pump", True),
            switch("spa_pump", True),
            # The guest cap applies to whatever is already on the panel too.
            {"action": "spa_setpoint_max", "value": limits.spa_max},
            switch("spa_heater", True),
        ],
        "hot_tub_off": [switch("spa_heater", False), switch("spa_pump", False)],
        "guest_toggles": suggest_toggles(det),
        "weather": {},
    })


# ---- store --------------------------------------------------------------------------

def public(cfg: AppConfig) -> dict[str, Any]:
    return cfg.model_dump(mode="json")


class ConfigStore:
    """The live config. `path=None` keeps it in memory only (tests, embedding)."""

    def __init__(self, path: str | Path | None = None, limits: Limits | None = None) -> None:
        self.path = Path(path) if path else None
        self.default_limits = limits or Limits()
        self._saved: AppConfig | None = None
        self._defaults: AppConfig | None = None
        # Sections still good in a settings file that is otherwise invalid.
        self._kept: dict[str, Any] = {}
        self.version = 0
        self._load()

    @classmethod
    def from_env(cls) -> ConfigStore:
        return cls(os.environ.get("CONFIG_PATH") or DEFAULT_PATH)

    @property
    def saved(self) -> bool:
        return self._saved is not None

    @property
    def light_key(self) -> str | None:
        """The owner's light, if they picked one. Doesn't build the defaults, so it can
        be asked before the panel has answered."""
        return self._saved.equipment.light if self._saved else None

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            log.info("no saved settings at %s; using defaults from the panel", self.path)
            return
        except OSError as exc:
            log.error("can't read settings %s (%s); using defaults", self.path, exc)
            return
        doc: Any = None
        try:
            doc = json.loads(raw)
            # The panel hasn't answered yet, so a limit it makes irrelevant (chill
            # without a chiller) must not throw away everything the owner saved.
            cfg = check_document(parse(doc), chill=False, two_heaters=False)
        except (ValueError, ConfigInvalid) as exc:
            # The next save replaces the file.
            log.error("ignoring invalid settings file %s (%s); using defaults", self.path, exc)
            self._keep_sections(doc)
            return
        self._saved = cfg
        self.version = cfg.version

    def _keep_sections(self, doc: Any) -> None:
        """One bad field (a hand edit) must not bring back a heater the owner said isn't
        there, or temperatures they ruled out: keep the sections that are fine."""
        for name, model in (("equipment", EquipmentDoc), ("limits", LimitsDoc), ("temp_control", TempControlDoc)):
            if not isinstance(doc, dict) or name not in doc:
                continue
            try:
                section = model.model_validate(doc[name])
                base = build_defaults(self.default_limits, Detected())
                check_document(base.model_copy(update={name: section}), chill=False, two_heaters=False)
            except (ValueError, ConfigInvalid):
                continue
            if isinstance(section, EquipmentDoc):
                section.setup_done = False  # the rest is gone: offer setup
            self._kept[name] = section
        if self._kept:
            log.warning("kept from that file: %s", ", ".join(self._kept))

    def current(self, det: Detected) -> AppConfig:
        """The live document. Defaults depend on what the panel reports, so they are
        rebuilt; when they change the version moves, which tells pages to refetch."""
        if self._saved is not None:
            if all(t.lock_when_covered is not None for t in self._saved.guest_toggles):
                return self._saved
            return self._saved.model_copy(update={"guest_toggles": [
                t.model_copy(update={"lock_when_covered": cover_locked(t, det)}) for t in self._saved.guest_toggles]})
        d = build_defaults(self.default_limits, det).model_copy(update=self._kept)
        if self._defaults is None or public(d) != public(self._defaults):
            if self._defaults is not None:
                self.version += 1
            self._defaults = d
        return self._defaults.model_copy(update={"version": self.version})

    def save(self, cfg: AppConfig, expected_version: int) -> AppConfig:
        """Persist and apply. Synchronous (no await between the version check and
        the swap), so two concurrent saves can't both pass the check."""
        if expected_version != self.version:
            raise StaleVersion(STALE_DETAIL)
        new = cfg.model_copy(update={"version": self.version + 1})
        if self.path is not None:
            self._write(new)
        self._saved = new
        self.version = new.version
        return new

    def reset(self) -> None:
        if self.path is not None:
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                log.error("can't delete settings %s: %s", self.path, exc)
                raise StorageUnavailable(STORAGE_DETAIL) from exc
        self._saved = None
        self._defaults = None
        self._kept = {}
        self.version += 1

    def _write(self, cfg: AppConfig) -> None:
        assert self.path is not None
        data = json.dumps({"schema": SCHEMA, **public(cfg)}, indent=2, sort_keys=True) + "\n"
        d = self.path.parent
        tmp = None
        try:
            d.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=d)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            tmp = None
            try:
                dfd = os.open(d, os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            except OSError:
                pass  # some filesystems can't fsync a directory; the rename is done
        except OSError as exc:
            log.error("can't save settings to %s: %s", self.path, exc)
            raise StorageUnavailable(STORAGE_DETAIL) from exc
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
