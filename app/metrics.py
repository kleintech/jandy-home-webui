"""Prometheus metrics: water and air temperatures, set points and the main equipment.

Rendered by hand in the text exposition format (no client library needed for a dozen
gauges). Reading /metrics never counts as someone watching, so a scraper doesn't keep
the fast poll running; it does keep the slow idle poll (IDLE_POLL_SECONDS) going, so
there are readings while nobody has the page open.

Readings are left out rather than repeated when they would be wrong:
- the last good refresh is older than STALE_AFTER poll intervals (cloud unreachable,
  or no idle polling and nobody watching), so a graph shows a gap, not a flat line;
- a water temperature is only real with water moving past the sensor: the pool's while
  the filter pump runs in pool mode, the spa's in spa mode.

The equipment gauges are switch states (a heater switched on, not necessarily firing).
The dashboard marks them on its temperature graphs.
"""

from __future__ import annotations

import time

from .service import HEATPUMP_KEY, PoolService

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
# Readings older than this many poll intervals are left out.
STALE_AFTER = 3
EQUIPMENT = ("filter_pump", "spa_mode", "spa_heater", "pool_heater")
HEAT_PUMP_MODES = ("heat", "chill")


def _fresh(svc: PoolService) -> bool:
    # While someone watches, the app polls every POLL_SECONDS, so a gap shows sooner.
    interval = svc.poll_seconds if svc._viewed_recently() else (svc.idle_poll_seconds or svc.poll_seconds)
    return svc.panel_snap.connected and time.monotonic() - svc.last_ok <= STALE_AFTER * interval


def render(svc: PoolService) -> str:
    # What the panel reported, not the overlay of what was just commanded: right after
    # Hot Tub On the page shows spa mode, but no water reaches the spa sensor yet.
    s = svc.panel_snap
    fresh = _fresh(svc)
    unit = s.unit or "F"
    out: list[str] = []

    def gauge(name: str, help_: str, samples: list[tuple[dict[str, str], float | int | None]]) -> None:
        samples = [(labels, v) for labels, v in samples if v is not None]
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} gauge")
        for labels, v in samples:
            lbl = ",".join(f'{k}="{val}"' for k, val in labels.items())
            out.append(f"{name}{{{lbl}}} {v}" if lbl else f"{name} {v}")

    gauge("jandy_up", "1 if the last refresh from iAqualink is recent and the panel is online.",
          [({}, int(fresh))])
    gauge("jandy_last_refresh_timestamp_seconds", "Unix time of the last refresh with the panel online.",
          [({}, round(svc.last_ok_unix, 3) if svc.last_ok_unix is not None else None)])
    if fresh:
        pool_flow = s.filter_pump and not s.spa_mode
        gauge("jandy_water_temperature", "Water temperature, only while water flows past the sensor.", [
            ({"body": "pool", "unit": unit}, s.pool_temp if pool_flow else None),
            ({"body": "spa", "unit": unit}, s.spa_temp if s.spa_mode else None),
        ])
        gauge("jandy_air_temperature", "Air temperature at the panel.", [({"unit": unit}, s.air_temp)])
        gauge("jandy_set_point", "Temperature set points.", [
            ({"set_point": "spa", "unit": unit}, s.spa_set),
            ({"set_point": "pool_heat", "unit": unit}, s.pool_heat_set),
            # Same rule as the page: no chill set point unless the pool chills.
            ({"set_point": "pool_chill", "unit": unit}, s.pool_chill_set if svc.has_chiller() else None),
        ])
        adv = s.advanced or {}
        hp_dev = (adv.get("devices") or {}).get(HEATPUMP_KEY)
        equipment = [({"equipment": e}, int(bool(getattr(s, e)))) for e in EQUIPMENT]
        if hp_dev is not None:
            equipment.append(({"equipment": "heat_pump"}, int(bool(hp_dev.get("on")))))
        gauge("jandy_equipment_on", "1 if the equipment is switched on.", equipment)
        # Whether an on heat pump heats or chills, as the panel says: only a heat pump
        # that can chill has a mode (any other only heats). Not the owner's chiller
        # setting: a pool chilling though the owner said it can't is still chilling.
        mode = str((adv.get("heatpump") or {}).get("mode") or "").strip().lower()
        known = hp_dev is not None and mode in HEAT_PUMP_MODES
        gauge("jandy_heat_pump_mode", "1 for the mode the heat pump is in (heat or chill).",
              [({"mode": m}, int(m == mode)) for m in HEAT_PUMP_MODES] if known else [])
    return "\n".join(out) + "\n"
