"""In-memory stand-in for the Jandy, for UI work and tests (JANDY_BACKEND=mock)."""

from __future__ import annotations

import asyncio
import copy
from dataclasses import replace

from .. import advanced as adv
from .. import equipment
from .base import BackendError, Snapshot, Switch

# Jandy LED WaterColors effects as the iaqualink backend presents them.
COLORS = [
    "White", "Sky Blue", "Cobalt Blue", "Caribbean Blue", "Spring Green", "Emerald Green",
    "Emerald Rose", "Magenta", "Violet", "Slow Splash", "Fast Splash", "USA!",
    "Fat Tuesday", "Disco Tech",
]

# What a real panel's get_home said (flattened), minus anything identifying. The
# `response` hex ends with the ASCII panel model, like the real one.
SAMPLE_HOME = {
    "status": "Online",
    "response": "AQU='70','00 01 " + " ".join(f"{b:02X}" for b in b"B0316823 RS-4 Combo") + "'",
    "system_type": "0",
    "temp_scale": "F",
    "cover_pool": "1",
    "freeze_protection": "0",
    "solar_heater": "",
    "spa_salinity": "",
    "pool_salinity": "",
    "orp": "",
    "ph": "",
    "heatpump_info": {"isheatpumpPresent": True, "heatpumpstatus": "enabled", "isChillAvailable": True,
                      "heatpumpmode": "heat", "heatpumptype": "4-wired"},
    "swc_info": {"isswcPresent": True, "swcPoolValue": 25, "swcPoolStatus": "running"},
    "relay_count": "4",
}
SAMPLE_FIRMWARE = "4.39"

# Guest switches backed by Snapshot fields; every other device is in MockBackend.extra.
GUEST_KEYS = {
    "filter_pump": "pool_pump", "spa_mode": "spa_pump", "spa_heater": "spa_heater",
    "pool_heater": "pool_heater", "light": "aux_1",
}
HOME = [  # key, label, kind; labels as the panel would report them
    ("pool_pump", "Filter pump", "pump"), ("spa_pump", "Spa mode", "pump"),
    ("spa_heater", "Spa heater", "heater"), ("pool_heater", "Pool heater", "heater"),
]
DEVICES = HOME + [
    ("heatpump", "Heat pump", "heatpump"),
    ("aux_1", "Pool Light", "light"), ("aux_2", "Air Blower", "aux"), ("aux_3", "Wtr Feature", "aux"),
    ("aux_4", "Cleaner", "aux"), ("aux_5", "Aux V2", "aux"), ("aux_6", "Aux V3", "aux"),
    ("onetouch_1", "Spillover", "scene"), ("onetouch_2", "All OFF", "scene"),
]
_NO_HEAT_PUMP = {"isheatpumpPresent": False, "isChillAvailable": False}
_NO_SALT = {"isswcPresent": False}
# The pretend pools (MOCK_POOL), from the most to the least equipped. `home` replaces
# fields of SAMPLE_HOME, `state` of the starting Snapshot. The panels without a heater
# still read "0" for it: that is what a panel with nothing wired to its heater output is
# expected to say, so it is the owner who has to tell setup.
POOLS: dict[str, dict] = {
    # Everything: hot tub, heat pump with chill and gas heater, cover, water features.
    "full": {"devices": None, "home": {}, "state": {}},
    # Pool and spa with a spillover, one gas heater.
    "combo": {
        "devices": HOME + [
            ("aux_1", "Pool Light", "light"), ("aux_2", "Cleaner", "aux"), ("aux_3", "Air Blower", "aux"),
            ("aux_4", "Spillover", "aux"), ("aux_5", "Aux V2", "aux"), ("onetouch_1", "All OFF", "scene")],
        "home": {"cover_pool": "", "heatpump_info": _NO_HEAT_PUMP, "swc_info": _NO_SALT},
        "state": {"pool_chill_set": None, "pool_heat_set": 80, "spa_set": 100},
    },
    # Just a pool: no spa, no heater.
    "pool_only": {
        "devices": [HOME[0], HOME[3],
                    ("aux_1", "Pool Light", "light"), ("aux_2", "Cleaner", "aux"), ("aux_3", "Aux3", "aux"),
                    ("aux_4", "Aux V1", "aux"), ("onetouch_1", "All OFF", "scene")],
        "home": {"system_type": "1", "cover_pool": "", "heatpump_info": _NO_HEAT_PUMP},
        "state": {"pool_chill_set": None, "spa_present": False, "spa_temp": None, "spa_set": 54},
    },
    # A pool heated by a heat pump that can't chill, with a waterfall.
    "heat_pump": {
        "devices": [HOME[0], HOME[3], ("heatpump", "Heat pump", "heatpump"),
                    ("aux_1", "Pool Light", "light"), ("aux_2", "Waterfall", "aux"), ("aux_3", "Cleaner", "aux"),
                    ("aux_4", "Aux V1", "aux")],
        "home": {"system_type": "1", "cover_pool": "", "swc_info": _NO_SALT,
                 "heatpump_info": {**SAMPLE_HOME["heatpump_info"], "isChillAvailable": False}},
        "state": {"pool_chill_set": None, "spa_present": False, "spa_temp": None, "spa_set": 54},
    },
}
SETPOINT_RANGE = {"min": 34, "max": 104}

# The Settings "Simulator": positions as the `cover_pool` codes a real panel sends.
SIM_COVER = {"open": "0", "partially_open": "3", "closed": "1"}


class MockBackend:
    def __init__(self, latency: float = 0.0, pool: str = "full") -> None:
        if pool not in POOLS:
            raise SystemExit(f"MOCK_POOL={pool!r}: pick one of {', '.join(POOLS)}")
        preset = POOLS[pool]
        self.pool = pool
        self.light_key: str | None = None
        self._preset_devices = preset["devices"]
        self.latency = latency
        self.calls: list[tuple] = []
        self.state = Snapshot(
            connected=True,
            filter_pump=True,
            spa_temp=97,
            pool_temp=84,
            air_temp=78,
            spa_set=101,
            pool_heat_set=84,
            pool_chill_set=90,
            light_available=True,
            light_color="White",
            light_colors=list(COLORS),
            light_cycles=True,
        )
        self.state = replace(self.state, **preset["state"])
        # Edit to try other panel readings (tests and UI work); the switch rows
        # below are filled in from the live mock state on each refresh.
        self.home = {k: (dict(v) if isinstance(v, dict) else v) for k, v in {**SAMPLE_HOME, **preset["home"]}.items()}
        # Advanced-only devices (not guest switches), and the heat pump / salt cell.
        self.extra = {k: k == "heatpump" for k, _, _ in self.devices if k not in GUEST_KEYS.values()}
        self.hp_mode = "heat"
        self.salt = {"pool_pct": 25, "spa_pct": 10, "boost": {
            "status": "off", "hours": 24, "remaining_hours": None, "remaining_mins": None,
            "mode": "pool", "dip_enabled": True}}

    @property
    def devices(self) -> list[tuple[str, str, str]]:
        return DEVICES if self._preset_devices is None else self._preset_devices

    async def _wait(self) -> None:
        if self.latency:
            await asyncio.sleep(self.latency)

    async def start(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def refresh(self) -> Snapshot:
        s = self.state
        def bit(on: bool) -> str:
            return "1" if on else "0"
        home = {
            **self.home,
            "pool_pump": bit(s.filter_pump),
            "spa_pump": bit(s.spa_mode),
            "spa_heater": "1" if s.spa_heater else "0",
            "pool_heater": bit(s.pool_heater),
        }
        def on(kinds: tuple[str, ...]) -> list[str]:
            return [label for key, label, kind in self.devices if kind in kinds and self._is_on(key)]
        return replace(
            s,
            light_colors=list(s.light_colors),
            pool_cover=equipment.pool_cover(home),
            equipment=equipment.build(home, status="Online", firmware=SAMPLE_FIRMWARE,
                                      aux_on=on(("aux", "light")), scenes_on=on(("scene",))),
            advanced=self._advanced(),
        )

    # ---- simulator (only this backend has one) ---------------------------------------

    def simulator(self) -> dict:
        """The pretend panel's cover (None: this pool has none) and air temperature, as
        last set."""
        return {"cover": equipment.pool_cover(self.home), "air_temp": self.state.air_temp}

    def simulate(self, *, cover: str | None = None, air_temp: int | None = None) -> None:
        if cover is not None:
            if equipment.pool_cover(self.home) is None:
                raise BackendError("this pretend pool has no cover")
            self.home["cover_pool"] = SIM_COVER[cover]
        if air_temp is not None:
            self.state.air_temp = air_temp

    # ---- owner "Advanced" controls ---------------------------------------------------

    def switch_keys(self) -> dict[str, str]:
        present = {k for k, _, _ in self.devices}
        return {n: k for n, k in GUEST_KEYS.items() if k in present}

    def _is_on(self, key: str) -> bool:
        for name, k in GUEST_KEYS.items():
            if k == key:
                return bool(getattr(self.state, "light_on" if name == "light" else name))
        return bool(self.extra.get(key))

    def _advanced(self) -> dict:
        roles = {k: n for n, k in GUEST_KEYS.items()}
        devices = {key: adv.device_entry(key, label, kind, self._is_on(key), roles.get(key))
                   for key, label, kind in self.devices}
        light_on = self.state.light_on
        hp, swc = self.home["heatpump_info"], self.home["swc_info"]
        chill = hp.get("isChillAvailable") is True
        return {
            "devices": devices,
            "heatpump": {"status": "enabled" if self.extra["heatpump"] else "off", "type": "4-wired",
                         "mode": self.hp_mode if chill else None,
                         "modes": ["heat", "chill"] if chill else []} if "heatpump" in devices else None,
            "setpoint_ranges": {"spa": dict(SETPOINT_RANGE) if self.state.spa_present else None,
                                "pool_heat": dict(SETPOINT_RANGE),
                                "pool_chill": dict(SETPOINT_RANGE) if chill else None},
            "lights": [{"key": "aux_1", "type": "color", "effects": list(COLORS),
                        "effect": self.state.light_color if light_on else None,
                        "brightness": None, "brightness_step": None}],
            "vsp": [],  # like the real panel: no variable-speed pump
            "salt": {"present": swc.get("isswcPresent") is True, "status": "running",
                     "output": self.salt["pool_pct"]},
        }

    async def adv_set_switch(self, key: str, on: bool) -> None:
        if key not in {k for k, _, _ in self.devices}:
            raise BackendError("the controller has no such device")
        self.calls.append(("adv_set_switch", key, on))
        await self._wait()
        for name, k in GUEST_KEYS.items():
            if k == key:
                setattr(self.state, "light_on" if name == "light" else name, on)
                return
        self.extra[key] = on

    async def adv_set_heatpump_mode(self, mode: str) -> None:
        self.calls.append(("adv_set_heatpump_mode", mode))
        await self._wait()
        self.hp_mode = mode

    async def adv_set_light_effect(self, key: str, effect: str) -> None:
        if key != "aux_1" or effect not in COLORS:
            raise BackendError("that light has no such effect")
        self.calls.append(("adv_set_light_effect", key, effect))
        await self._wait()
        self.state.light_on = True
        self.state.light_color = effect

    async def adv_set_light_brightness(self, key: str, brightness: int) -> None:
        raise BackendError("that light isn't dimmable")

    async def adv_set_vsp_preset(self, key: str, preset: str) -> None:
        raise BackendError("the controller has no such device")

    async def salt_config(self) -> dict:
        self.calls.append(("salt_config",))
        await self._wait()
        return copy.deepcopy(self.salt)

    async def set_salt(self, pool_pct: int, spa_pct: int) -> dict:
        adv.check_salt_pct(pool_pct)
        adv.check_salt_pct(spa_pct)
        self.calls.append(("set_salt", pool_pct, spa_pct))
        await self._wait()
        self.salt["pool_pct"], self.salt["spa_pct"] = pool_pct, spa_pct
        return copy.deepcopy(self.salt)

    async def salt_boost(self, action: str, hours: int | None, mode: str | None) -> dict:
        adv.boost_params(action, hours, mode)  # same validation as the real backend
        self.calls.append(("salt_boost", action, hours, mode))
        await self._wait()
        b = self.salt["boost"]
        b["status"] = {"start": "on", "stop": "off", "pause": "paused", "resume": "on"}[action]
        if action == "start":
            b.update(hours=hours, mode=mode, remaining_hours=hours, remaining_mins=0)
        elif action == "stop":
            b.update(remaining_hours=None, remaining_mins=None)
        return copy.deepcopy(self.salt)

    async def set_switch(self, name: Switch, on: bool) -> None:
        if name not in self.switch_keys():
            raise BackendError(f"the controller has no device for {name.replace('_', ' ')}")
        self.calls.append(("set_switch", name, on))
        await self._wait()
        attr = "light_on" if name == "light" else name
        setattr(self.state, attr, on)

    async def set_light_color(self, color: str) -> None:
        self.calls.append(("set_light_color", color))
        await self._wait()
        self.state.light_on = True
        self.state.light_color = color

    async def set_spa_setpoint(self, temp: int) -> None:
        self.calls.append(("set_spa_setpoint", temp))
        await self._wait()
        self.state.spa_set = temp

    async def set_pool_setpoints(self, heat: int, chill: int | None) -> None:
        self.calls.append(("set_pool_setpoints", heat, chill))
        await self._wait()
        self.state.pool_heat_set = heat
        if chill is not None:
            self.state.pool_chill_set = chill
