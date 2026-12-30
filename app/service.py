"""Guest-level pool rules on top of a Backend.

Everything a guest can do goes through here, so the limits (spa max 103, pool heat
min, chill max, chill >= heat + 5, spillover vs water features) are enforced on
the server and not just by the sliders.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import tempfile
import time
from pathlib import Path
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from .backends.base import Backend, BackendError, Snapshot, StaleData, Switch
from .config_store import (PANEL_MAX, AppConfig, ConfigInvalid, ConfigStore, Detected, GuestToggle, LightStep, Limits,
                           SpaMaxStep, SwitchStep)

__all__ = ["Limits", "PoolService", "RuleError", "SequenceError", "UnknownToggle"]

log = logging.getLogger(__name__)

DEFAULT_COLOR = "White"
# After we switch something, the cloud can keep reporting the old state for a while.
# Trust what we commanded for this long, so a second tap (or a second guest) doesn't
# send the same toggle again and undo the first.
SETTLE_SECONDS = 20.0
# One retry when the controller sends an incomplete update just before a command.
STALE_RETRY_SECONDS = 2.0
# Only poll the iAqualink cloud while someone has the page open: a viewer polls
# /api/state every few seconds, so no request for this long means nobody is looking.
IDLE_SECONDS = 60.0
# With nobody watching, keep polling (every IDLE_POLL_SECONDS) only while something
# has read /metrics this recently: a Prometheus recording history. No scraper, no
# background polling.
SCRAPE_WINDOW_SECONDS = 900.0


class RuleError(Exception):
    """A request the house rules don't allow (maps to HTTP 409/422)."""


class UnknownToggle(RuleError):
    """No guest toggle with that id (HTTP 404)."""


class SequenceError(BackendError):
    """A Hot Tub On/Off step failed at the controller; the message (generic, safe
    for guests) says which step, and the steps after it were not run."""


# Which device kinds each kind of configured step / guest toggle may drive.
FITS = {
    "switch": frozenset({"pump", "heater", "heatpump", "aux", "vsp"}),
    "scene": frozenset({"scene"}),
    "light": frozenset({"light"}),
    "toggle": frozenset({"aux", "light", "scene"}),
}
# When the panel's device list isn't known (controller unreachable), keys are checked
# against the shapes the backends produce instead; a run re-checks the real panel.
KNOWN_KEYS = {
    "switch": re.compile(r"(pool_pump|spa_pump|spa_heater|pool_heater|solar_heater|heatpump|aux_[A-Za-z0-9]{1,3})"),
    "scene": re.compile(r"onetouch_\d{1,2}"),
    "light": re.compile(r"aux_[A-Za-z0-9]{1,3}|icl_zone_\d{1,2}"),
    "toggle": re.compile(r"aux_[A-Za-z0-9]{1,3}|icl_zone_\d{1,2}|onetouch_\d{1,2}"),
}
SEQUENCE_NAMES = {"hot_tub_on": "Hot Tub On", "hot_tub_off": "Hot Tub Off"}
# Every panel has these names, so a Hot Tub step may use them whether or not this one
# currently reports the device (set_mode skips what the pool doesn't have).
FIXED_SWITCHES = frozenset({"pool_pump", "spa_pump", "spa_heater", "pool_heater"})
ROLE_LABELS = {
    "filter_pump": "Filter pump", "spa_mode": "Spa mode", "spa_heater": "Spa heater",
    "pool_heater": "Pool heater", "light": "The light",
}
SCENE_KEY = re.compile(r"onetouch_\d{1,2}")
# Temp Control (guest): which heat sources run.
#   off       heat pump/chiller, pool heater and spa heater all off
#   maintain  heat pump/chiller only (pool mode only, and only when the air is warm
#             enough for the heat pump to be worth running)
#   high_heat the heater: pool heater in pool mode, spa heater in spa mode
# What guests see depends on what the pool has (temp_control_state): a heat source it
# doesn't have isn't offered, and a pool with a single one just says "Heat".
TEMP_SETTINGS = ("off", "maintain", "high_heat")
HEATPUMP_KEY = "heatpump"
MAINTAIN_MIN_AIR_F = 60
# The Temp Control setting saved when Hot Tub On runs, restored by Hot Tub Off.
RESTORE_FILE = "temp_control.json"
SCENE_TOGGLE_WARNING = "OneTouch scenes can switch pumps and heaters; guests will be able to run it"


class PoolService:
    def __init__(self, backend: Backend, limits: Limits | None = None, poll_seconds: float = 15,
                 settle_seconds: float = SETTLE_SECONDS, stale_retry_seconds: float = STALE_RETRY_SECONDS,
                 idle_seconds: float = IDLE_SECONDS, idle_poll_seconds: float = 0,
                 config: ConfigStore | None = None) -> None:
        self.backend = backend
        # Live settings (limits, Hot Tub sequences, guest toggles, weather). Without a
        # store: defaults from `limits`, kept in memory.
        self.config = config or ConfigStore(None, limits or Limits())
        # What the pool has, from the last good refresh (kept while it's unreachable).
        self.detected = Detected()
        self.idle_seconds = idle_seconds
        # With nobody watching but /metrics being scraped, still refresh this often
        # (0 = never), so the history has readings. Never faster than poll_seconds.
        self.idle_poll_seconds = (max(idle_poll_seconds, poll_seconds)
                                  if idle_poll_seconds > 0 and math.isfinite(idle_poll_seconds) else 0)
        self._last_viewer = float("-inf")
        self._last_refresh = float("-inf")
        # When a refresh last succeeded with the panel online (monotonic, and Unix time),
        # and what the panel itself reported then, without the commanded overlay
        # (for /metrics: a reading must be the panel's, not what we just asked for).
        self._last_scrape = float("-inf")
        self.last_ok = float("-inf")
        self.last_ok_unix: float | None = None
        self.panel_snap = Snapshot(connected=False)
        # Commands waiting for (or holding) the lock; page polls never queue behind them.
        self._cmd_pending = 0
        self.settle_seconds = settle_seconds
        self.stale_retry_seconds = stale_retry_seconds
        self._commanded: dict[str, tuple[bool, float]] = {}
        # The same, by device key (owner Advanced controls). Guest and owner commands
        # are recorded in both, so neither can toggle what the other just switched.
        self._dev_commanded: dict[str, tuple[bool, float]] = {}
        # Set points we wrote (spa_set / pool_heat_set / pool_chill_set), trusted the
        # same way: a lagging cloud must not make the next request validate the
        # chill/heat spread against the value from before our write.
        self._sp_commanded: dict[str, tuple[int, float]] = {}
        self.poll_seconds = poll_seconds
        self.snap = Snapshot()
        self.updated_at: datetime | None = None
        # The pool's unit as last read. snap.unit is a default while the panel is offline.
        self.known_unit: str | None = None
        self.busy: str | None = None
        self._lock = asyncio.Lock()
        self._poller: asyncio.Task | None = None
        # Pool heat sources from before Hot Tub On; None = nothing to restore.
        # Kept next to the settings file so a restart while the hot tub runs still
        # restores it.
        cfg_path = getattr(self.config, "path", None)
        self._restore_path: Path | None = Path(cfg_path).parent / RESTORE_FILE if cfg_path else None
        self._restore: dict[str, bool | None] | None = self._load_restore()

    # ---- lifecycle -----------------------------------------------------------------

    async def start(self) -> None:
        try:
            await self.backend.start()
            await self._refresh()
        except Exception as exc:
            # Come up anyway; the poller keeps retrying and the UI shows "can't reach".
            log.warning("initial connect failed: %s", exc)
        self._poller = asyncio.create_task(self._poll_loop())

    async def close(self) -> None:
        if self._poller:
            self._poller.cancel()
        await self.backend.close()

    def _viewed_recently(self) -> bool:
        return time.monotonic() - self._last_viewer <= self.idle_seconds

    def note_scrape(self) -> None:
        """/metrics was read: someone records history, so keep the idle poll going."""
        self._last_scrape = time.monotonic()

    def _scraped_recently(self) -> bool:
        return time.monotonic() - self._last_scrape <= max(SCRAPE_WINDOW_SECONDS, 3 * self.idle_poll_seconds)

    def _due(self, interval: float | None = None) -> bool:
        return time.monotonic() - self._last_refresh >= (self.poll_seconds if interval is None else interval)

    async def _refresh_if_due(self, interval: float | None = None) -> None:
        if self._lock.locked() or self._cmd_pending or not self._due(interval):
            return  # a command or another refresh is running and will update state
        try:
            async with self._lock:
                if self._due(interval):
                    await self._refresh()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("refresh failed: %s", exc)

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(self.poll_seconds / 3)
            if self._viewed_recently():
                await self._refresh_if_due()
            elif self.idle_poll_seconds and self._scraped_recently():
                await self._refresh_if_due(self.idle_poll_seconds)

    async def viewer_state(self) -> dict[str, Any]:
        """State for a page poll: marks someone as watching, and if the last
        refresh is older than a poll interval (nobody was watching), refreshes
        before answering so a freshly opened page shows current data."""
        self._last_viewer = time.monotonic()
        await self._refresh_if_due()
        return self.state()

    async def _refresh(self) -> Snapshot:
        self._last_refresh = time.monotonic()
        self._follow_light()
        try:
            snap = await self.backend.refresh()
        except StaleData:
            raise  # keep showing the last good snapshot
        except BackendError:
            self.snap.connected = self.panel_snap.connected = False
            raise
        except Exception as exc:
            self.snap.connected = self.panel_snap.connected = False
            raise BackendError(f"unexpected reply: {exc!r}") from exc
        self.panel_snap = snap
        self.snap = self._overlay_commanded(replace(snap))
        self.updated_at = datetime.now(UTC)
        if snap.connected:
            self.last_ok = time.monotonic()
            self.last_ok_unix = time.time()
            self.known_unit = snap.unit
            self._detect()
        return self.snap

    def _follow_light(self) -> None:
        """Use the light picked in Settings. When that is another light than before, what
        we last sent to the old one says nothing about it (only called with a refresh,
        so never in the middle of a command)."""
        if self.backend.light_key == self.config.light_key:
            return
        was = self._switch_keys().get("light")
        self.backend.light_key = self.config.light_key
        now = self._switch_keys().get("light")
        if now != was:
            self._commanded.pop("light", None)
            pending = self._dev_commanded.get(now) if now else None
            if pending:
                self._commanded["light"] = pending

    def _detect(self) -> None:
        s, devices = self.snap, self._devices()
        self.detected = Detected(
            spa=s.spa_present, heater=s.heater_present, heat_pump=HEATPUMP_KEY in devices,
            chill=s.pool_chill_set is not None,
            # Stays: a cover that stops reporting hasn't gone (see _cover_state).
            cover=s.pool_cover is not None or self.detected.cover,
            circuits=tuple((k, d["label"], d["kind"]) for k, d in devices.items()
                           if d["kind"] in ("aux", "scene") and not d.get("placeholder") and d["label"] != k))

    def _overlay_commanded(self, snap: Snapshot) -> Snapshot:
        now = time.monotonic()
        changes = {}
        for name, (on, at) in list(self._commanded.items()):
            attr = "light_on" if name == "light" else name
            if now - at > self.settle_seconds or getattr(snap, attr) == on:
                del self._commanded[name]  # settled, or the controller caught up
            else:
                changes[attr] = on
        for attr, (value, at) in list(self._sp_commanded.items()):
            if now - at > self.settle_seconds or getattr(snap, attr) == value:
                del self._sp_commanded[attr]
            elif getattr(snap, attr) is not None:
                changes[attr] = value
        snap = replace(snap, **changes) if changes else snap
        return self._overlay_devices(snap)

    def _overlay_devices(self, snap: Snapshot) -> Snapshot:
        devices = (snap.advanced or {}).get("devices")
        if not self._dev_commanded or not devices:
            return snap
        now = time.monotonic()
        out = dict(devices)
        for key, (on, at) in list(self._dev_commanded.items()):
            cur = devices.get(key)
            if now - at > self.settle_seconds or (cur is not None and cur.get("on") == on):
                del self._dev_commanded[key]
            elif cur is not None:
                out[key] = {**cur, "on": on}
        snap.advanced = {**snap.advanced, "devices": out}
        return snap

    def _switch_keys(self) -> dict[str, str]:
        try:
            return dict(self.backend.switch_keys())
        except Exception as exc:
            log.warning("switch key lookup failed: %r", exc)
            return {}

    def _pending_device(self, key: str) -> bool | None:
        """What we last commanded this device to, while the cloud hasn't caught up."""
        entry = self._dev_commanded.get(key)
        if entry and time.monotonic() - entry[1] <= self.settle_seconds:
            return entry[0]
        return None

    def _set_device_on(self, key: str, on: bool, now: float) -> None:
        self._dev_commanded[key] = (on, now)
        devices = (self.snap.advanced or {}).get("devices")
        if devices and key in devices:
            self.snap.advanced = {**self.snap.advanced,
                                  "devices": {**devices, key: {**devices[key], "on": on}}}

    def _note_device(self, key: str, on: bool) -> None:
        """Record an owner command on a device, and on any guest switch it drives."""
        now = time.monotonic()
        self._set_device_on(key, on, now)
        for name, k in self._switch_keys().items():
            if k == key:
                self._commanded[name] = (on, now)
                setattr(self.snap, "light_on" if name == "light" else name, on)

    def _note_setpoints(self, **values: int | None) -> None:
        """Record set points we just wrote (spa_set=, pool_heat_set=, pool_chill_set=)."""
        now = time.monotonic()
        for attr, value in values.items():
            if value is not None:
                self._sp_commanded[attr] = (value, now)
                setattr(self.snap, attr, value)

    def _pending_guest(self, name: str) -> bool | None:
        """What we last commanded a guest switch to, while the cloud hasn't caught up."""
        entry = self._commanded.get(name)
        if entry and time.monotonic() - entry[1] <= self.settle_seconds:
            return entry[0]
        return None

    def _note_guest(self, name: str, on: bool) -> None:
        """Record a guest command, also against the device key it drives."""
        now = time.monotonic()
        self._commanded[name] = (on, now)
        key = self._switch_keys().get(name)
        if key:
            self._set_device_on(key, on, now)

    # ---- configuration -------------------------------------------------------------

    def app_config(self) -> AppConfig:
        """The live settings document (saved, or the defaults for this panel)."""
        return self.config.current(self.detected)

    def config_changed(self) -> None:
        """Settings were just saved or reset. Picking another light makes the last
        reading describe the wrong one: read again."""
        if self.config.light_key != self.backend.light_key:
            self._last_refresh = float("-inf")

    # What the pool has: the panel's reading, and the owner's word from setup.

    def has_spa(self) -> bool:
        return self.detected.spa and self.app_config().equipment.spa

    def has_heater(self) -> bool:
        return self.detected.heater and self.app_config().equipment.heater

    def has_chiller(self) -> bool:
        return self.detected.chill and self.app_config().equipment.chiller is not False

    def spa_text(self, text: str) -> str:
        """A message for the page, with the owner's word for the hot tub."""
        if self.app_config().equipment.spa_name == "Hot Tub":
            return text
        return text.replace("Hot Tub", "Spa").replace("hot tub", "spa")

    def _heater_here(self, spa: bool) -> bool:
        """There is a heater for this mode: a panel can have an output for only one."""
        return self.has_heater() and ("spa_heater" if spa else "pool_heater") in self._switch_keys()

    @property
    def limits(self) -> Limits:
        """The owner's limits. Ones saved before the panel showed its chiller or heat
        pump may contradict each other there; widen the upper ones just enough that the
        page never offers a range the server would refuse."""
        lim = self.app_config().limits.to_limits()
        if self.detected.chill:
            heat_min = min(lim.pool_heat_min, PANEL_MAX - lim.min_spread)
            lim = replace(lim, pool_heat_min=heat_min,
                          pool_chill_max=max(lim.pool_chill_max, heat_min + lim.min_spread))
        return lim

    def _devices(self) -> dict[str, dict[str, Any]]:
        return (self.snap.advanced or {}).get("devices") or {}

    def _role_of(self, key: str, keys: dict[str, str] | None = None) -> str | None:
        """The guest switch (filter_pump, bubbles, ...) a device key drives, if any."""
        for name, k in (keys if keys is not None else self._switch_keys()).items():
            if k == key:
                return name
        return None

    def _key_known(self, key: str) -> bool:
        return key in self._devices() or self._role_of(key) is not None

    def _key_on(self, key: str) -> bool:
        role = self._role_of(key)
        if role is not None:
            return bool(getattr(self.snap, "light_on" if role == "light" else role))
        return bool(self._devices().get(key, {}).get("on"))

    def check_config_devices(self, cfg: AppConfig) -> None:
        """Every key in the document must be a device the panel reports and of a kind
        that fits its use. While the device list isn't known (controller
        unreachable), keys are checked against the shapes backends produce; a run
        re-checks against the panel. Raises ConfigInvalid naming the field."""
        devices = self._devices() if self.snap.connected else {}
        keys = self._switch_keys()
        lights = {x.get("key"): x for x in (self.snap.advanced or {}).get("lights") or []}

        def check(where: str, key: str, use: str) -> None:
            if key in FIXED_SWITCHES:
                if use == "switch":
                    return
                if use == "toggle":
                    raise ConfigInvalid(f"{where}.key: {key} is a pump or heater; guests can't switch it")
            if devices:
                d = devices.get(key)
                if d is None:
                    raise ConfigInvalid(f"{where}.key: the controller has no device {key!r}")
                if d["kind"] not in FITS[use]:
                    raise ConfigInvalid(f"{where}.key: {d['label']} ({key}) can't be used as a {use}")
            elif not KNOWN_KEYS[use].fullmatch(key):
                raise ConfigInvalid(f"{where}.key: {key!r} isn't a known {use} device")

        if cfg.equipment.light is not None:
            check_light = cfg.equipment.light
            if devices:
                if devices.get(check_light, {}).get("kind") != "light":
                    raise ConfigInvalid(f"equipment.light: {check_light} isn't a light on the controller")
            elif not KNOWN_KEYS["light"].fullmatch(check_light):
                raise ConfigInvalid(f"equipment.light: {check_light!r} isn't a known light")
        for seq in ("hot_tub_on", "hot_tub_off"):
            for i, st in enumerate(getattr(cfg, seq)):
                if isinstance(st, SpaMaxStep):
                    continue
                where = f"{seq}.{i}"
                check(where, st.key, st.action)
                if isinstance(st, LightStep) and st.effect is not None and devices:
                    entry = lights.get(st.key) or {}
                    guest_color = keys.get("light") == st.key and st.effect in self.snap.light_colors
                    if st.effect not in (entry.get("effects") or []) and not guest_color:
                        raise ConfigInvalid(f"{where}.effect: that light has no effect {st.effect!r}")
        for i, t in enumerate(cfg.guest_toggles):
            check(f"guest_toggles.{i}", t.key, "toggle")

    def toggle_warnings(self, cfg: AppConfig) -> list[str]:
        """Things the owner should know about a document that is otherwise fine."""
        devices = self._devices()
        out = []
        for t in cfg.guest_toggles:
            d = devices.get(t.key)
            if (d is not None and d.get("kind") == "scene") or SCENE_KEY.fullmatch(t.key):
                out.append(f"{t.label}: {SCENE_TOGGLE_WARNING}")
        return out

    def _step_problem(self, st) -> str | None:
        """Why a Hot Tub step can't run against the current (fresh) snapshot: the
        device is gone, is the wrong kind for the step, or the light has no such
        effect. None when it can run."""
        if isinstance(st, SpaMaxStep):
            return None
        keys = self._switch_keys()
        role = self._role_of(st.key, keys)
        d = self._devices().get(st.key)
        if d is None:
            if role is None:
                return "the controller doesn't report that device"
        elif d["kind"] not in FITS[st.action] and not (
                st.action == "switch" and role is not None and role != "light"):
            return f"{d['label']} can't be used as a {st.action}"
        if isinstance(st, LightStep) and st.on and st.effect is not None:
            if not (role == "light" and st.effect in self.snap.light_colors):
                entry = next((x for x in (self.snap.advanced or {}).get("lights") or []
                              if x.get("key") == st.key), None)
                if entry is None or st.effect not in (entry.get("effects") or []):
                    return f"that light has no effect {st.effect!r}"
        return None

    def toggles_state(self, cfg: AppConfig) -> list[dict[str, Any]]:
        out = []
        for t in cfg.guest_toggles:
            blocker = next((o for o in (cfg.toggle(c) for c in t.conflicts)
                            if o is not None and self._key_on(o.key)), None)
            out.append({
                "id": t.id,
                "label": t.label,
                "on": self._key_on(t.key),
                "modes": list(t.modes),
                "available": self._key_known(t.key),
                "blocked_by": blocker.label if blocker else None,
                # The pool cover's state ("closed" / "partially_open") when it keeps
                # this toggle from being turned on, else None.
                "cover_blocked": self._cover_blocks(t),
            })
        return out

    def _cover_blocks(self, t: GuestToggle) -> str | None:
        """The cover state that keeps this toggle from being turned on, or None."""
        c = self._cover_state()
        return c if t.lock_when_covered and c in ("closed", "partially_open", "unknown") else None

    def _cover_state(self) -> str | None:
        """None on a pool without a cover; "unknown" when the panel has reported one but
        this reading leaves it blank."""
        return self.snap.pool_cover or ("unknown" if self.detected.cover else None)

    # ---- temp control --------------------------------------------------------------

    def _heatpump_on(self) -> bool | None:
        d = self._devices().get(HEATPUMP_KEY)
        return None if d is None else bool(d.get("on"))

    def temp_control_setting(self) -> str:
        """What the panel is doing now, as a Temp Control setting."""
        s = self.snap
        if s.spa_mode:
            return "high_heat" if s.spa_heater else "off"
        if s.pool_heater:
            return "high_heat"
        return "maintain" if self._heatpump_on() else "off"

    def _maintain_blocker(self) -> str | None:
        """Why Maintain can't be picked now (a short code), or None."""
        if self.snap.spa_mode:
            return "mode"
        if self._heatpump_on() is None:
            return "no_heatpump"
        air = self._air_f()
        if air is None or air < MAINTAIN_MIN_AIR_F:
            return "air"
        return None

    def _air_f(self) -> float | None:
        """Air temperature in °F (a °C panel's reading converted), or None."""
        a = self.snap.air_temp
        if not isinstance(a, (int, float)):
            return None
        return a * 9 / 5 + 32 if str(self.snap.unit or "F").upper().startswith("C") else float(a)

    def _chill_above(self, heat: int, lim: Limits) -> int | None:
        """For a pool whose owner says it can't chill, though the panel holds a chill set
        point: where that has to go to stay min_spread above `heat`. None: leave it."""
        chill = self.snap.pool_chill_set
        return None if chill is None or chill >= heat + lim.min_spread else heat + lim.min_spread

    def _high_heat_limits(self, lim: Limits, chill_supported: bool) -> dict[str, int]:
        """Pool caps while the heater runs. Its own, higher cap only exists next to a
        heat pump; a pool with just a heater has the one highest temperature. The panel
        keeps chill at least min_spread above heat, so heat stops where chill would
        pass the panel's top."""
        heat_max = max(lim.pool_heat_max, lim.pool_high_heat_max) if self.detected.heat_pump else lim.pool_heat_max
        if chill_supported:
            heat_max = min(heat_max, PANEL_MAX - lim.min_spread)
        return {"high_heat_max": heat_max,
                "high_heat_chill_max": max(lim.pool_chill_max, min(PANEL_MAX, heat_max + lim.min_spread))}

    def _heat_max(self, lim: Limits) -> int:
        """Highest pool heat outside High Heat, with room above it for the chill set point
        if the panel holds one (guests may not see it)."""
        if self.snap.pool_chill_set is None:
            return lim.pool_heat_max
        top = lim.pool_chill_max if self.has_chiller() else PANEL_MAX
        return min(lim.pool_heat_max, top - lim.min_spread)

    async def _fit_maintain_setpoints(self) -> None:
        """Before Maintain: bring pool set points left high by High Heat back under
        the Maintain caps (pool_heat_max / pool_chill_max), keeping the spread."""
        lim = self.limits
        heat, chill = self.snap.pool_heat_set, self.snap.pool_chill_set
        if heat is None:
            return
        cap = self._heat_max(lim)
        if not self.has_chiller():
            if heat > cap:
                await self.backend.set_pool_setpoints(cap, self._chill_above(cap, lim))
                self._note_setpoints(pool_heat_set=cap, pool_chill_set=self._chill_above(cap, lim))
            return
        if chill is not None:
            cap = min(cap, lim.pool_chill_max - lim.min_spread)
        new_heat = min(heat, cap)
        new_chill = None if chill is None else min(max(chill, new_heat + lim.min_spread), lim.pool_chill_max)
        if new_heat == heat and new_chill == chill:
            return
        await self.backend.set_pool_setpoints(new_heat, new_chill)
        self._note_setpoints(pool_heat_set=new_heat, pool_chill_set=new_chill)

    def _pool_high_heat_allowed(self) -> bool:
        """May guests use the heater for the pool: there is one, and the owner lets them."""
        return self._heater_here(spa=False) and self.app_config().temp_control.pool_high_heat

    def temp_labels(self) -> dict[str, str]:
        """What guests call each setting. With one heat source there is nothing to tell
        apart, so it is just "Heat" (a heat pump that also chills does more than that)."""
        hp = self.detected.heat_pump
        return {
            "off": "Off",
            "maintain": "Heat" if hp and not self.has_heater() and not self.has_chiller() else "Maintain",
            "high_heat": "High Heat" if hp else "Heat",
        }

    def temp_options(self) -> list[str]:
        """The settings guests can pick in the current mode; empty = nothing to control."""
        spa = self.snap.spa_mode
        on = []
        if not spa and self.detected.heat_pump:
            on.append("maintain")
        # A heater that is already on still shows, so it can be seen and turned off.
        if (self._heater_here(spa) if spa else self._pool_high_heat_allowed()) or self.temp_control_setting() == "high_heat":
            on.append("high_heat")
        return ["off", *on] if on else []

    def _can_set_temp(self) -> bool:
        """Whether a set point does anything in this mode. A heat pump keeps the spa set
        point meaningful even though Temp Control leaves it alone in hot tub mode."""
        return bool(self.temp_options()) or self.detected.heat_pump

    def temp_control_state(self) -> dict[str, Any]:
        return {
            "setting": self.temp_control_setting(),
            "options": self.temp_options(),
            "labels": self.temp_labels(),
            "set_temp": self._can_set_temp(),
            "pool_high_heat": self._pool_high_heat_allowed(),
            "maintain_blocked": self._maintain_blocker(),
            "maintain_min_air": MAINTAIN_MIN_AIR_F,
        }

    def _load_restore(self) -> dict[str, bool | None] | None:
        if self._restore_path is None:
            return None
        try:
            v = json.loads(self._restore_path.read_text(encoding="utf-8")).get("restore")
        except FileNotFoundError:
            return None
        except (OSError, ValueError, AttributeError) as exc:
            log.warning("ignoring %s: %s", self._restore_path, exc)
            return None
        if (isinstance(v, dict) and isinstance(v.get("pool_heater"), bool)
                and (v.get("heatpump") is None or isinstance(v.get("heatpump"), bool))):
            return {"pool_heater": v["pool_heater"], "heatpump": v.get("heatpump")}
        log.warning("ignoring %s: unexpected contents", self._restore_path)
        return None

    def _save_restore(self, value: dict[str, bool | None] | None) -> None:
        """Remember (or forget) the pool heat sources to restore. A failed write is
        logged, never fatal: the in-memory value still works until a restart."""
        self._restore = value
        if self._restore_path is None:
            return
        d = self._restore_path.parent
        tmp = None
        try:
            if value is None:
                self._restore_path.unlink(missing_ok=True)
                return
            d.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".tc-", suffix=".tmp", dir=d)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"restore": value}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._restore_path)
            tmp = None
        except OSError as exc:
            log.error("can't save %s: %s", self._restore_path, exc)
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    async def _apply_temp(self, setting: str, spa: bool) -> None:
        """Switch the heat sources for a setting: everything that must be off first,
        then the one that must be on. Never toggles what is already right."""
        keys = self._switch_keys()
        hp = self._heatpump_on() is not None
        want = {
            "pool_heater": setting == "high_heat" and not spa,
            "spa_heater": setting == "high_heat" and spa,
        }
        want_hp = setting == "maintain"
        if want_hp and not hp:
            raise RuleError("there is no heat pump on the controller")
        if spa and setting == "off" and not self.has_heater():
            hp = False  # the heat pump is what heats this spa, and nothing here turns it back on
        offs = [n for n, on in want.items() if not on and n in keys]
        ons = [n for n, on in want.items() if on]
        for n in offs:
            await self._ensure(n, False)  # type: ignore[arg-type]
        if hp and not want_hp:
            await self._ensure_key(HEATPUMP_KEY, False)
        if want_hp:
            await self._ensure_key(HEATPUMP_KEY, True)
        for n in ons:
            if n not in keys:
                raise RuleError(f"{ROLE_LABELS[n]} isn't on the controller")
            # Settings may have been saved while the others were being switched off.
            if not (self.has_heater() if spa else self._pool_high_heat_allowed()):
                raise RuleError("the heater was just turned off in Settings")
            await self._ensure(n, True)  # type: ignore[arg-type]

    async def set_temp_control(self, setting: str, mode: str | None = None) -> dict[str, Any]:
        if setting not in TEMP_SETTINGS:
            raise RuleError(f"unknown temp control setting {setting!r}")

        async def action() -> None:
            spa = self.snap.spa_mode
            if mode is not None and (mode == "spa") != spa:
                raise RuleError(f"the {'hot tub' if spa else 'pool'} is on now; check the page and try again")
            name = self.temp_labels()[setting]
            if setting == "high_heat" and not self._heater_here(spa):
                raise RuleError(f"this {'hot tub' if spa else 'pool'} has no heater")
            if setting == "high_heat" and not spa and not self._pool_high_heat_allowed():
                raise RuleError(f"{name} is turned off for the pool")
            if setting == "maintain":
                why = self._maintain_blocker()
                if why == "mode":
                    raise RuleError(f"{name} isn't available while the hot tub is on")
                if why == "no_heatpump":
                    raise RuleError("there is no heat pump on the controller")
                if why == "air":
                    raise RuleError(f"{name} is disabled while the air is below {MAINTAIN_MIN_AIR_F}°")
            if self._restore is not None:
                # A guest change while the hot tub runs: Hot Tub Off won't restore
                # the earlier pool setting (owner's rule). In pool mode a leftover
                # (Hot Tub On that never reached spa) is stale anyway.
                self._save_restore(None)
            if setting == "maintain":
                await self._fit_maintain_setpoints()
            await self._apply_temp(setting, spa)

        return await self._run(action)

    async def stop_cold_maintain(self) -> dict[str, Any]:
        """Maintain is on but the air has dropped below its minimum: turn the heat
        pump off. The page asks for this when it is opened; everything is decided here
        from a fresh reading, so any other time it switches nothing. Returns the state
        plus `maintain_stopped`: whether this call turned it off."""
        stopped = False

        async def action() -> None:
            nonlocal stopped
            air = self._air_f()
            # No air reading blocks picking Maintain, but is no reason to stop it.
            if self.temp_control_setting() != "maintain" or air is None or air >= MAINTAIN_MIN_AIR_F:
                return
            if self._restore is not None:
                self._save_restore(None)  # stale in pool mode, as in set_temp_control
            await self._ensure_key(HEATPUMP_KEY, False)
            stopped = True
            log.info("Maintain turned off: the air is %.0f°F, below %d°F", air, MAINTAIN_MIN_AIR_F)

        return {**await self._run(action), "maintain_stopped": stopped}

    # ---- state ---------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        cfg = self.app_config()
        s, lim = self.snap, self.limits
        chill_supported = s.pool_chill_set is not None and self.has_chiller()
        return {
            "connected": s.connected,
            "busy": self.busy is not None,
            "busy_mode": self.busy,
            "unit": s.unit,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "mode": "spa" if s.spa_mode else "pool",
            "air_temp": s.air_temp,
            "light": {
                "available": s.light_available,
                "on": s.light_on,
                # The color control rests on White whenever the light is off, so the
                # next guest who switches it on gets white unless they pick otherwise.
                "color": (s.light_color or DEFAULT_COLOR) if s.light_on else DEFAULT_COLOR,
                "colors": s.light_colors,
                "cycles": s.light_cycles,
            },
            "spa": {
                "current_temp": s.spa_temp,
                "set_temp": s.spa_set,
                "set_min": lim.spa_min,
                "set_max": lim.spa_max,
            },
            "pool": {
                "current_temp": s.pool_temp,
                "heat_set": s.pool_heat_set,
                "chill_set": s.pool_chill_set if chill_supported else None,
                "heat_min": lim.pool_heat_min,
                "heat_max": self._heat_max(lim),
                "chill_min": lim.pool_heat_min + lim.min_spread,
                "chill_max": lim.pool_chill_max,
                # While Temp Control is High Heat (the chill set point unused, but
                # still kept min_spread above heat).
                **self._high_heat_limits(lim, s.pool_chill_set is not None),
                "min_spread": lim.min_spread,
                "chill_supported": chill_supported,
                # "closed" | "partially_open" | "open" | "unknown" | None (no cover).
                "cover": self._cover_state(),
            },
            "temp_control": self.temp_control_state(),
            # Mock backend only (the key is absent on a real pool): what Settings >
            # Simulator shows.
            **({"simulator": self.backend.simulator()} if self.has_simulator else {}),
            # What the pool has: the page hides the rest.
            "has": {
                # Still shown if the panel somehow is in spa mode, so it can be turned off.
                "spa": self.has_spa() or s.spa_mode,
                "heater": self.has_heater(),
                "heat_pump": self.detected.heat_pump,
                "chill": self.has_chiller(),
                "cover": self.detected.cover,
                # What the panel itself says, whatever the owner chose.
                "panel_spa": self.detected.spa,
                "panel_heater": self.detected.heater,
                "panel_chill": self.detected.chill,
            },
            "setup_done": cfg.equipment.setup_done,
            "spa_name": cfg.equipment.spa_name,
            "toggles": self.toggles_state(cfg),
            # The page refetches /api/config when this changes.
            "config_version": cfg.version,
            "equipment": self._equipment(),
        }

    def _equipment(self) -> dict[str, Any]:
        """The owner's read-only equipment rows (see app/equipment.py). When the
        last refresh failed, the rows are the last good ones and the Controller row
        says so."""
        groups = [
            {**g, "rows": [dict(r) for r in g.get("rows", [])]}
            for g in (self.snap.equipment or {}).get("groups", [])
        ]
        if not self.snap.connected:
            row = {"id": "status", "label": "Controller", "value": "Not reachable", "warn": True}
            panel = next((g for g in groups if g.get("id") == "panel"), None)
            if panel is None:
                groups.append({"id": "panel", "title": "Panel", "note": None, "rows": [row]})
            else:
                rows = panel["rows"]
                current = next((r for r in rows if r.get("id") == "status"), None)
                if current is None:
                    rows.insert(0, row)
                elif current.get("value") == "Online":
                    current.update(row)
        return {"groups": groups}

    # ---- commands ------------------------------------------------------------------

    async def _ensure(self, name: Switch, on: bool) -> None:
        """Set a switch only if it isn't already there (Jandy commands are toggles).
        While an earlier command is still settling, the same request is a no-op and
        the reverse is refused: the cloud (and the library's cache, which decides
        whether turn_on/turn_off sends anything) still shows the old state, so the
        reverse would be silently dropped."""
        pending = self._pending_guest(name)
        if pending is not None:
            if pending == on:
                return
            raise RuleError(f"{ROLE_LABELS.get(name, name)} is still changing; try again in a few seconds")
        current = getattr(self.snap, "light_on" if name == "light" else name)
        if current != on:
            await self.backend.set_switch(name, on)
            self._note_guest(name, on)
            setattr(self.snap, "light_on" if name == "light" else name, on)

    @property
    def has_simulator(self) -> bool:
        return hasattr(self.backend, "simulate")

    async def simulate(self, cover: str | None, air_temp: int | None) -> dict[str, Any]:
        """Change the pretend panel's readings (mock backend only). Switches nothing:
        the page then follows it like any other panel change."""
        async def action():
            if cover is not None and self.backend.simulator()["cover"] is None:
                raise RuleError("this pretend pool has no cover")
            self.backend.simulate(cover=cover, air_temp=air_temp)
        return await self._run(action)

    async def _run(self, action) -> dict[str, Any]:
        self._cmd_pending += 1
        try:
            return await self._run_locked(action)
        finally:
            self._cmd_pending -= 1

    async def _run_locked(self, action) -> dict[str, Any]:
        async with self._lock:
            # Decide from fresh state: a stale cache plus a toggle command would flip
            # something the wrong way.
            try:
                await self._refresh()
            except StaleData:
                await asyncio.sleep(self.stale_retry_seconds)
                try:
                    await self._refresh()
                except StaleData as exc:
                    raise BackendError("the controller isn't reporting its state right now; try again") from exc
            if not self.snap.connected:
                raise BackendError("the controller is offline")
            try:
                await action()
            finally:
                try:
                    await self._refresh()
                except Exception as exc:
                    log.warning("refresh after command failed: %s", exc)
        return self.state()

    async def _ensure_key(self, key: str, on: bool, label: str | None = None) -> None:
        """Switch a device by key only if it isn't already there. A guest switch's
        device goes through _ensure (guest settle overlay); any other through the
        owner path (device settle overlay), refusing a reversal while it settles (naming
        it `label`, or what the panel calls it)."""
        role = self._role_of(key)
        if role is not None:
            await self._ensure(role, on)  # type: ignore[arg-type]
            return
        d = self._devices().get(key)
        if d is None:
            raise RuleError("that device isn't on the controller")
        pending = self._pending_device(key)
        if pending is not None:
            if pending == on:
                return  # already commanded; the cloud hasn't caught up yet
            raise RuleError(f"{label or d['label']} is still changing; try again in a few seconds")
        if d.get("on") == on:
            return
        await self.backend.adv_set_switch(key, on)
        self._note_device(key, on)

    async def _light_step(self, st: LightStep) -> None:
        if not st.on or st.effect is None:
            await self._ensure_key(st.key, st.on)
            return
        if self._role_of(st.key) == "light" and st.effect in self.snap.light_colors:
            # The guest light: same path as the color chips (White maps onto the
            # panel's own white).
            if self.snap.light_on and self.snap.light_color == st.effect:
                return
            await self.backend.set_light_color(st.effect)
            self._note_guest("light", True)
            return
        entry = next((x for x in (self.snap.advanced or {}).get("lights") or []
                      if x.get("key") == st.key), None)
        if entry is None or st.key not in self._devices():
            raise RuleError("that light isn't on the controller")
        if st.effect not in (entry.get("effects") or []):
            raise RuleError("that light has no such effect")
        if self._pending_device(st.key) is False:
            raise RuleError("the light is still turning off; try again in a few seconds")
        if self._devices()[st.key].get("on") and entry.get("effect") == st.effect:
            return
        await self.backend.adv_set_light_effect(st.key, st.effect)
        self._note_device(st.key, True)

    async def _run_step(self, st, lim: Limits) -> None:
        if isinstance(st, SpaMaxStep):
            # Never above the guest cap, even if the step says more.
            cap = min(st.value, lim.spa_max)
            if self.snap.spa_set is not None and self.snap.spa_set > cap:
                await self.backend.set_spa_setpoint(cap)
                self._note_setpoints(spa_set=cap)
        elif isinstance(st, LightStep):
            await self._light_step(st)
        else:  # switch / scene: the device's own on/off state decides
            await self._ensure_key(st.key, st.on)

    def describe_step(self, st) -> str:
        if isinstance(st, SpaMaxStep):
            return f"spa set point at most {st.value}"
        label = self._devices().get(st.key, {}).get("label") or st.key
        if isinstance(st, LightStep) and st.on and st.effect:
            return f"{label} {st.effect}"
        return f"{label} {'on' if st.on else 'off'}"

    async def _refresh_between_steps(self) -> bool:
        """Fresh state before the next Hot Tub step (an earlier step, e.g. a OneTouch
        scene, may have switched what the next one decides on). False when the
        controller didn't give a usable state (stale twice, error, offline)."""
        for attempt in range(2):
            try:
                await self._refresh()
                return self.snap.connected
            except StaleData:
                if attempt == 0:
                    await asyncio.sleep(self.stale_retry_seconds)
            except Exception as exc:
                log.warning("refresh between steps failed: %r", exc)
                return False
        return False

    async def set_mode(self, mode: str) -> dict[str, Any]:
        """Hot Tub On (spa) / Off (pool): the configured steps, in order. Every step
        is checked against the fresh panel (device present, kind fits, light effect
        exists) before anything is sent; after each step the state is read again and
        the next step decides from that (plus the settle overlay). A failing step, or
        a state that can't be read between steps, stops the sequence and the error
        says which step."""
        if mode not in ("pool", "spa"):
            raise RuleError(f"unknown mode {mode!r}")
        seq = "hot_tub_on" if mode == "spa" else "hot_tub_off"
        name = SEQUENCE_NAMES[seq]

        async def action() -> None:
            cfg = self.app_config()
            if not self.has_spa() and not (mode == "pool" and self.snap.spa_mode):
                raise RuleError("this pool has no hot tub")
            steps, lim = list(getattr(cfg, seq)), cfg.limits.to_limits()
            here = self._switch_keys()

            def skip(st) -> bool:
                """Never light a heater the owner says isn't there (turning one off is
                fine), and leave out one the panel has no output for."""
                return (isinstance(st, SwitchStep) and st.key in ("spa_heater", "pool_heater")
                        and (st.key not in here or (st.on and not self.has_heater())))

            steps = [st for st in steps if not skip(st)]
            n = len(steps)
            for i, st in enumerate(steps, 1):
                problem = self._step_problem(st)
                if problem:
                    log.warning("%s step %d (%s): %s", name, i, st, problem)
                    raise RuleError(f"{name} can't run: step {i} of {n} ({self.describe_step(st)}): "
                                    f"{problem}; check Settings")
            # Hot Tub On from pool mode remembers the pool heat sources (pool
            # heater, heat pump) as they are, so Hot Tub Off can put back exactly
            # that, including combinations Temp Control can't name.
            was_spa = self.snap.spa_mode
            saving = mode == "spa" and not was_spa
            if saving:
                self._save_restore({"pool_heater": bool(self.snap.pool_heater),
                                    "heatpump": self._heatpump_on()})
            self.busy = mode
            try:
                for i, st in enumerate(steps, 1):
                    if i > 1 and not await self._refresh_between_steps():
                        prev = self.describe_step(steps[i - 2])
                        log.warning("%s: no usable state after step %d (%s)", name, i - 1, prev)
                        raise RuleError(f"{name} stopped after step {i - 1} of {n} ({prev}): the "
                                        "controller didn't report its state; the steps after it weren't run")
                    if skip(st):
                        continue  # Settings were saved meanwhile: the heater is gone
                    what = self.describe_step(st)
                    problem = self._step_problem(st)  # the panel may have changed meanwhile
                    if problem:
                        log.warning("%s stopped at step %d (%s): %s", name, i, what, problem)
                        raise RuleError(f"{name} stopped at step {i} of {n} ({what}): {problem}; "
                                        "the steps after it weren't run")
                    try:
                        await self._run_step(st, lim)
                    except RuleError as exc:
                        log.warning("%s stopped at step %d (%s): %s", name, i, what, exc)
                        raise RuleError(f"{name} stopped at step {i} of {n} ({what}): {exc}") from exc
                    except Exception as exc:
                        # Details (library text, URLs) go to the log, not to guests.
                        log.warning("%s failed at step %d (%s): %r", name, i, what, exc)
                        raise SequenceError(f"{name} stopped at step {i} of {n} ({what}); "
                                            "the steps after it weren't run") from exc
                # Hot Tub On sends exactly its steps (the default ones turn the spa
                # heater on, which is High Heat). Hot Tub Off then puts back the pool
                # heat sources remembered above.
                if mode == "pool" and was_spa and self._restore is not None:
                    await self._restore_pool_heat(name)
            finally:
                self.busy = None
                # A Hot Tub On that never reached spa mode leaves nothing to restore
                # (a later Hot Tub Off must not apply a leftover).
                if saving and not self.snap.spa_mode:
                    self._save_restore(None)

        return await self._run(action)

    async def _restore_pool_heat(self, name: str) -> None:
        """After Hot Tub Off: put the pool heater and heat pump back as they were
        before Hot Tub On. One-shot: the saved state is dropped first, so a failure
        never leaves a leftover for a later Hot Tub Off. The heat pump is not turned
        back on while the air is too cold for Maintain, nor the pool heater while the
        owner has High Heat turned off for the pool."""
        saved = self._restore
        self._save_restore(None)
        if saved is None:
            return
        if not await self._refresh_between_steps():
            raise RuleError(f"{name} finished (the hot tub is off), but the controller didn't "
                            "report its state, so Temp Control wasn't put back")
        if self.snap.spa_mode:
            log.warning("%s: panel still in spa mode; Temp Control not put back", name)
            return
        want_hp = saved.get("heatpump")
        if want_hp and self._maintain_blocker() == "air":
            log.info("%s: heat pump left off (air below %s°F)", name, MAINTAIN_MIN_AIR_F)
            want_hp = False
        hp_known = self._heatpump_on() is not None
        has_pool = "pool_heater" in self._switch_keys()
        had_pool = bool(saved.get("pool_heater")) and has_pool
        # High Heat turned off for the pool: never relight it, but if it is still
        # burning (the owner lit it), leave it alone too.
        want_pool = had_pool and self._pool_high_heat_allowed()
        try:
            # Off first, then on; _ensure/_ensure_key skip what is already right.
            if has_pool and not had_pool:
                await self._ensure("pool_heater", False)
            if hp_known and want_hp is False:
                await self._ensure_key(HEATPUMP_KEY, False)
            if hp_known and want_hp:
                await self._ensure_key(HEATPUMP_KEY, True)
            if want_pool:
                await self._ensure("pool_heater", True)
        except RuleError as exc:
            raise RuleError(f"{name} finished (the hot tub is off), but Temp Control "
                            f"couldn't be put back: {exc}") from exc
        except Exception as exc:
            log.warning("%s: putting Temp Control back failed: %r", name, exc)
            raise SequenceError(f"{name} finished (the hot tub is off), but Temp Control "
                                "couldn't be put back") from exc

    async def set_light(self, on: bool) -> dict[str, Any]:
        async def action() -> None:
            if on and self.snap.light_colors and DEFAULT_COLOR in self.snap.light_colors:
                if self._recently_commanded("light", True):
                    return  # double tap; the first one is still taking effect
                # Turning on always starts at white; picking a color is a separate step.
                await self.backend.set_light_color(DEFAULT_COLOR)
                self._note_guest("light", True)
            else:
                await self._ensure("light", on)

        return await self._run(action)

    def _recently_commanded(self, name: str, on: bool) -> bool:
        entry = self._commanded.get(name)
        return bool(entry and entry[0] == on and time.monotonic() - entry[1] <= self.settle_seconds)

    async def set_light_color(self, color: str) -> dict[str, Any]:
        async def action() -> None:
            if color not in self.snap.light_colors:
                raise RuleError(f"unknown light color {color!r}")
            await self.backend.set_light_color(color)
            self._note_guest("light", True)

        return await self._run(action)

    async def set_spa_setpoint(self, temp: int) -> dict[str, Any]:
        async def action() -> None:
            # Limits read under the lock, after the refresh: a settings save that
            # landed while this request queued applies to it.
            lim = self.limits
            if not self.has_spa() and not self.snap.spa_mode:  # running: it can be turned down
                raise RuleError("this pool has no hot tub")
            if not lim.spa_min <= temp <= lim.spa_max:
                raise RuleError(f"hot tub temperature must be between {lim.spa_min} and {lim.spa_max}")
            await self.backend.set_spa_setpoint(temp)
            self._note_setpoints(spa_set=temp)

        return await self._run(action)

    async def set_pool_setpoints(self, heat: int, chill: int | None) -> dict[str, Any]:
        async def action() -> None:
            lim = self.limits  # under the lock, after the refresh (see set_spa_setpoint)
            # A heater that is running anyway can still be turned down.
            if not self.has_heater() and not self._can_set_temp():
                raise RuleError("this pool has no heater")
            chiller = self.snap.pool_chill_set is not None and self.has_chiller()
            heat_max, chill_max = lim.pool_heat_max if chiller else self._heat_max(lim), lim.pool_chill_max
            if not self.snap.spa_mode and self.temp_control_setting() == "high_heat":
                hh = self._high_heat_limits(lim, self.snap.pool_chill_set is not None)
                heat_max, chill_max = hh["high_heat_max"], hh["high_heat_chill_max"]
            if not lim.pool_heat_min <= heat <= heat_max:
                raise RuleError(f"pool heat set point must be between {lim.pool_heat_min} and {heat_max}")
            # Checked against fresh state: whether there is a chiller decides the rules.
            write_chill = chill
            if not chiller:
                if chill is not None:
                    raise RuleError("this pool has no chiller" if self.snap.pool_chill_set is not None
                                    else "this controller has no chill set point")
                write_chill = self._chill_above(heat, lim)
            else:
                if chill is None:
                    raise RuleError("chill_set is required")
                if chill > chill_max:
                    raise RuleError(f"pool chill set point can't exceed {chill_max}")
                if chill - heat < lim.min_spread:
                    raise RuleError(f"chill must be at least {lim.min_spread} degrees above heat")
            await self.backend.set_pool_setpoints(heat, write_chill)
            self._note_setpoints(pool_heat_set=heat, pool_chill_set=write_chill)

        return await self._run(action)

    # ---- guest toggles -------------------------------------------------------------

    async def set_toggle(self, tid: str, on: bool) -> dict[str, Any]:
        """A configured guest toggle. Conflicts are checked against fresh state (a
        conflicting toggle that is on refuses the request)."""
        if self.app_config().toggle(tid) is None:
            raise UnknownToggle("no such control")

        async def action() -> None:
            cfg = self.app_config()
            t = cfg.toggle(tid)
            if t is None:
                raise RuleError("that control was just removed; reload the page")
            if not self._key_known(t.key):
                raise RuleError(f"{t.label} isn't available on the controller")
            kind = self._devices().get(t.key, {}).get("kind")
            if t.key in FIXED_SWITCHES or (kind is not None and kind not in FITS["toggle"]):
                # A hand-edited file, or saved while the panel couldn't be asked.
                log.warning("guest toggle %r drives %s (%s); refused", tid, t.key, kind)
                raise RuleError(f"{t.label} runs a pump or heater; guests can't switch it")
            if on:
                # The page greys these out; one that is still running can be turned off.
                if ("spa" if self.snap.spa_mode else "pool") not in t.modes:
                    raise RuleError(f"{t.label} is disabled while the hot tub is {'on' if self.snap.spa_mode else 'off'}")
                cover = self._cover_blocks(t)
                if cover:
                    raise RuleError(f"{t.label} is disabled: the panel isn't reporting the cover" if cover == "unknown"
                                    else f"{t.label} is disabled while the cover is {cover.replace('_', ' ')}")
                for cid in t.conflicts:
                    other = cfg.toggle(cid)
                    if other is not None and self._key_on(other.key):
                        raise RuleError(f"turn off {other.label} before {t.label}")
            await self._ensure_key(t.key, on, t.label)

        return await self._run(action)
