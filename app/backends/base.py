"""The contract between the guest-facing service and whatever talks to the Jandy.

The service only ever speaks in pool terms ("spa mode", "pool heater"); each backend maps
those onto its own device names. That keeps the business rules testable against the
mock and the Jandy-specific naming in one file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

# On/off things a guest can affect, directly or through a mode change.
Switch = Literal[
    "filter_pump",
    "spa_mode",
    "spa_heater",
    "pool_heater",
    "light",
]


@dataclass
class Snapshot:
    connected: bool = False
    unit: str = "F"
    filter_pump: bool = False
    spa_mode: bool = False
    spa_heater: bool = False
    pool_heater: bool = False
    spa_temp: int | None = None
    pool_temp: int | None = None
    air_temp: int | None = None
    spa_set: int | None = None
    pool_heat_set: int | None = None
    # None when the controller has no chiller / chill setpoint.
    pool_chill_set: int | None = None
    # What the panel says it has. False only when it is sure: a pool-only panel has no
    # spa; a blank heater reading means no heater output (a panel with the output but
    # nothing wired to it still reads "off", so the owner has the last word in setup).
    spa_present: bool = True
    heater_present: bool = True
    light_available: bool = False
    light_on: bool = False
    light_color: str | None = None
    light_colors: list[str] = field(default_factory=list)
    # Lights that change color by power-cycling (Jandy/Pentair/Hayward on a relay).
    light_cycles: bool = False
    # Pool cover position: "closed", "partially_open", "open"; None = the panel reports
    # no cover.
    pool_cover: str | None = None
    # Read-only owner view built by app.equipment.build(): {"groups": [...]}.
    equipment: dict = field(default_factory=dict)
    # Owner "Advanced" model of everything controllable, from the same refresh (see
    # app/advanced.py for the shape). Empty when the controller isn't reachable.
    advanced: dict = field(default_factory=dict)


class BackendError(Exception):
    """A command the controller rejected or could not be reached for."""


class StaleData(BackendError):
    """The controller answered, but with data the library ignored; the previous
    snapshot is still the best guess for display, but not safe to act on."""


class Backend(Protocol):
    # The light the guest page controls, picked in Settings; None = the panel's first.
    light_key: str | None

    async def start(self) -> None: ...

    async def close(self) -> None: ...

    async def refresh(self) -> Snapshot: ...

    async def set_switch(self, name: Switch, on: bool) -> None: ...

    async def set_light_color(self, color: str) -> None: ...

    async def set_spa_setpoint(self, temp: int) -> None: ...

    async def set_pool_setpoints(self, heat: int, chill: int | None) -> None: ...

    # ---- owner "Advanced" controls ---------------------------------------------------
    # Device keys come from Snapshot.advanced["devices"]; a backend must refuse a key
    # that isn't in its own current allowlist and must never build a command string
    # from one.

    def switch_keys(self) -> dict[str, str]:
        """Guest switch name -> the device key it drives (only those that resolve)."""
        ...

    async def adv_set_switch(self, key: str, on: bool) -> None: ...

    async def adv_set_heatpump_mode(self, mode: str) -> None: ...

    async def adv_set_light_effect(self, key: str, effect: str) -> None: ...

    async def adv_set_light_brightness(self, key: str, brightness: int) -> None: ...

    async def adv_set_vsp_preset(self, key: str, preset: str) -> None: ...

    async def salt_config(self) -> dict: ...

    async def set_salt(self, pool_pct: int, spa_pct: int) -> dict: ...

    async def salt_boost(self, action: str, hours: int | None, mode: str | None) -> dict: ...
