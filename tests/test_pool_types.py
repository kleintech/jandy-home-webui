"""Pools other than the one this was built for: no hot tub, no heater, one heater, only
a heat pump. Each test names the bug it would catch."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.backends.mock import POOLS, MockBackend
from app.config_store import ConfigStore, Detected, suggest_toggles
from app.main import create_app
from app.owner_auth import OwnerGate
from app.service import PoolService
from tests.test_iaqualink_backend import FakeCloud, commands, make_backend

PIN = "246802"


def open_client(backend, path=None):
    svc = PoolService(backend, poll_seconds=3600, settle_seconds=0, stale_retry_seconds=0,
                      config=ConfigStore(path) if path else None)
    c = TestClient(create_app(svc, OwnerGate(PIN, b"secret")))
    c.__enter__()
    assert c.post("/api/advanced/unlock", json={"pin": PIN}).status_code == 200
    return c


@pytest.fixture
def pool(tmp_path):
    """pool("combo", heater=False): a client on that pretend pool, set up like that."""
    opened = []

    def make(kind, **equipment):
        c = open_client(MockBackend(pool=kind), tmp_path / f"{kind}{len(opened)}.json")
        opened.append(c)
        if equipment:
            configure(c, equipment=equipment)
        c.backend = c.app.state.svc.backend
        return c

    yield make
    for c in opened:
        c.__exit__(None, None, None)


def configure(c, **sections):
    d = c.get("/api/config").json()
    for k, v in sections.items():
        d[k] = {**d[k], **v} if isinstance(v, dict) else v
    r = c.put("/api/config", json=d)
    assert r.status_code == 200, r.text
    return r.json()


def tc(c):
    return c.get("/api/state").json()["temp_control"]


def sent(c):
    return [x for x in c.backend.calls if x[0] != "salt_config"]


# ---- what guests are offered ---------------------------------------------------------

@pytest.mark.parametrize("kind,equipment,options,labels", [
    ("full", {}, ["off", "maintain", "high_heat"], ("Maintain", "High Heat")),
    ("combo", {}, ["off", "high_heat"], (None, "Heat")),
    ("pool_only", {"heater": False}, [], None),
    ("heat_pump", {"heater": False}, ["off", "maintain"], ("Heat", None)),
    ("full", {"heater": False}, ["off", "maintain"], ("Maintain", None)),  # it chills too
])
def test_temp_control_offers_what_the_pool_has(pool, kind, equipment, options, labels):
    # Bug: High Heat offered on a pool with no heater, "High Heat" where there is no
    # other heat, or "Heat" for a heat pump that also chills.
    t = tc(pool(kind, **equipment))
    assert t["options"] == options
    if labels:
        for setting, want in zip(("maintain", "high_heat"), labels):
            assert want is None or t["labels"][setting] == want


def test_spa_mode_of_a_heat_pump_only_pool_leaves_the_heat_pump_alone(pool):
    # Bug: High Heat offered there, and picking it (or Off) switched off the heat pump,
    # the only thing heating the spa.
    c = pool("full", heater=False)
    c.backend.state.spa_mode = True
    c.backend.state.spa_heater = False
    c.portal.call(c.app.state.svc._refresh)
    t = tc(c)
    assert t["options"] == [] and t["set_temp"] is True  # the spa set point still counts
    c.backend.calls.clear()
    assert c.post("/api/temp_control", json={"setting": "high_heat"}).status_code == 409
    assert c.post("/api/temp_control", json={"setting": "off"}).status_code == 200
    assert ("adv_set_switch", "heatpump", False) not in c.backend.calls


def test_hot_tub_on_never_lights_a_heater_that_isnt_there(pool):
    # Bug: the default Hot Tub On steps switch on the spa heater output of a pool whose
    # owner said it has none.
    c = pool("full", heater=False)
    r = c.post("/api/mode", json={"mode": "spa"})
    assert r.status_code == 200 and r.json()["mode"] == "spa"
    assert ("set_switch", "spa_heater", True) not in sent(c)


def test_heater_left_on_can_still_be_turned_off(pool):
    # Bug: a heater switched on at the panel hidden from a pool "without" one, so
    # nobody can see it or turn it off from the page.
    c = pool("pool_only", heater=False)
    c.backend.state.pool_heater = True
    c.portal.call(c.app.state.svc._refresh)
    assert tc(c)["options"] == ["off", "high_heat"]
    assert c.post("/api/temp_control", json={"setting": "off"}).status_code == 200
    assert c.backend.state.pool_heater is False
    assert tc(c)["options"] == []


def test_set_points_are_refused_when_nothing_heats(pool):
    # Bug: the API still writing a pool set point the page doesn't show.
    c = pool("pool_only", heater=False)
    assert tc(c)["set_temp"] is False
    r = c.post("/api/pool/setpoints", json={"heat_set": 80})
    assert r.status_code == 409 and not sent(c)


# ---- one heat source: one highest temperature --------------------------------------------

def test_single_heater_has_one_highest_temperature(pool):
    # Bug: the High Heat cap (99, which that owner never sees) letting guests heat a
    # gas-only pool past the "Pool heat, highest" the owner set.
    c = pool("combo")
    configure(c, limits={"pool_heat_min": 70, "pool_heat_max": 86})
    assert c.post("/api/temp_control", json={"setting": "high_heat"}).status_code == 200
    assert c.get("/api/state").json()["pool"]["high_heat_max"] == 86
    assert c.post("/api/pool/setpoints", json={"heat_set": 87}).status_code == 409
    assert c.post("/api/pool/setpoints", json={"heat_set": 70}).status_code == 200


def test_chill_and_high_heat_rules_only_count_where_they_apply(pool, tmp_path):
    # Bug: a gas-only owner unable to save limits because of a chill or High Heat limit
    # their Settings page doesn't show; or the saved file dropped at the next start.
    c = pool("combo")
    odd = {"pool_heat_min": 89, "pool_heat_max": 100}  # + spread 5 > chill 92; > High Heat 99
    configure(c, limits=odd)
    again = ConfigStore(c.app.state.svc.config.path)
    assert again.saved and again.current(Detected()).limits.pool_heat_max == 100
    full = pool("full")
    d = full.get("/api/config").json()
    d["limits"].update(odd)
    assert full.put("/api/config", json=d).status_code == 422


# ---- no hot tub --------------------------------------------------------------------------

def test_pool_only_panel_refuses_the_hot_tub_through_the_real_backend():
    # Bug: Hot Tub On toggling the spa pump and spa heater of a panel that has neither
    # (system_type 1), because the library still lists them.
    cloud = FakeCloud(chill=False)
    cloud._home("system_type")["system_type"] = "1"
    c = open_client(asyncio.run(make_backend(cloud)))
    try:
        s = c.get("/api/state").json()
        assert s["has"]["spa"] is False
        assert "bubbles" not in {t["id"] for t in s["toggles"]}
        cloud.sent.clear()
        assert c.post("/api/mode", json={"mode": "spa"}).status_code == 409
        assert c.post("/api/spa/setpoint", json={"set_temp": 90}).status_code == 409
        assert commands(cloud) == []
        keys = {i["key"] for g in c.get("/api/advanced").json()["switches"] for i in g["items"]}
        assert not keys & {"spa_pump", "spa_heater"}
    finally:
        c.__exit__(None, None, None)


def test_hidden_hot_tub_that_is_running_can_be_turned_off(pool):
    # Bug: the owner hides the hot tub, someone starts it at the panel, and the page
    # has no way out of spa mode.
    c = pool("full", spa=False)
    assert c.get("/api/state").json()["has"]["spa"] is False
    assert c.post("/api/mode", json={"mode": "spa"}).status_code == 409
    c.backend.state.spa_mode = True
    c.portal.call(c.app.state.svc._refresh)
    assert c.get("/api/state").json()["has"]["spa"] is True
    assert c.post("/api/mode", json={"mode": "pool"}).status_code == 200
    assert c.backend.state.spa_mode is False


# ---- suggested guest toggles -------------------------------------------------------------

def suggest(*circuits, spa=True):
    return {t["key"]: t for t in suggest_toggles(Detected(spa=spa, circuits=circuits))}


def test_only_circuits_with_a_clear_name_are_suggested():
    # Bug: guests handed the pool cleaner (aux_2 on many panels) as "Bubbles", or an
    # unused slot as "Water Features".
    got = suggest(("aux_1", "Pool Light", "aux"), ("aux_2", "Cleaner", "aux"), ("aux_3", "Aux3", "aux"),
                  ("aux_4", "Aux V1", "aux"), ("aux_5", "Booster Pump", "aux"), ("onetouch_1", "All OFF", "scene"))
    assert got == {}


@pytest.mark.parametrize("label,use", [
    ("Sheer Dscnts", "water_features"), ("Waterfall", "water_features"), ("Water Falls", "water_features"),
    ("Deck Jets", "water_features"), ("Bubblers", "water_features"), ("Wtr Feature", "water_features"),
    ("Air Blower", "bubbles"), ("Spa Jets", "bubbles"), ("SPILLOVER", "spillover"), ("Spa Spill", "spillover"),
])
def test_circuit_names_are_recognized(label, use):
    # Bug: "Deck Jets" or "Bubblers" taken for spa jets (shown in hot tub mode only).
    assert suggest(("aux_5", label, "aux"))["aux_5"]["id"] == use


def test_a_scene_is_only_suggested_for_the_spillover():
    # Bug: a scene called "Waterfall Party" (which may start pumps and heaters) given
    # to guests without the owner asking.
    assert suggest(("onetouch_2", "Waterfall Party", "scene"), ("onetouch_3", "Spa Jets", "scene")) == {}
    assert suggest(("onetouch_1", "Spillover", "scene"))["onetouch_1"]["id"] == "spillover"


def test_no_hot_tub_toggles_without_a_hot_tub():
    # Bug: "Bubbles", shown in hot tub mode only, on a pool that has no such mode.
    assert suggest(("aux_5", "Air Blower", "aux"), spa=False) == {}


# ---- settings saved by the version before -------------------------------------------------

OLD_DOC = {
    "schema": 1, "version": 4, "main_page": {}, "temp_control": {"pool_high_heat": True},
    "limits": {"spa_min": 80, "spa_max": 104, "pool_heat_min": 82, "pool_heat_max": 92,
               "pool_chill_max": 92, "min_spread": 5, "pool_high_heat_max": 99},
    "hot_tub_on": [{"action": "switch", "key": "spa_pump", "on": True}], "hot_tub_off": [],
    "guest_toggles": [
        {"id": "bubbles", "key": "aux_2", "label": "Bubbles", "modes": ["spa"], "conflicts": []},
        {"id": "spillover", "key": "aux_3", "label": "Overflow", "modes": ["pool"], "conflicts": ["falls"]},
        {"id": "falls", "key": "aux_4", "label": "Waterfall", "modes": ["pool"], "conflicts": ["spillover"]}],
    "weather": {"zip": "12345", "country": "us", "lat": None, "lon": None, "label": ""},
}


def test_settings_from_the_previous_version_carry_over(tmp_path):
    # Bug: an upgrade dropping the saved settings, sending the owner through setup, or
    # silently unlocking Spillover / Water Features under a closed cover.
    path = tmp_path / "c.json"
    path.write_text(json.dumps(OLD_DOC))
    c = open_client(MockBackend(), path)  # its cover is closed
    try:
        s, d = c.get("/api/state").json(), c.get("/api/config").json()
        assert d["version"] == 4 and d["limits"]["spa_max"] == 104 and d["weather"]["zip"] == "12345"
        assert s["setup_done"] is True and s["has"]["spa"] and s["has"]["heater"]
        assert {t["id"]: t["lock_when_covered"] for t in d["guest_toggles"]} == {
            "bubbles": False, "spillover": True, "falls": True}
        assert c.post("/api/toggle", json={"id": "falls", "on": True}).status_code == 409
        # Clearing a lock and saving sticks: the carry-over must not run again.
        d["guest_toggles"][2]["lock_when_covered"] = False
        assert c.put("/api/config", json=d).status_code == 200
        again = ConfigStore(path).current(Detected())
        assert again.toggle("falls").lock_when_covered is False
    finally:
        c.__exit__(None, None, None)


# ---- setup --------------------------------------------------------------------------------

def test_setup_is_offered_until_saved_and_again_after_a_reset(pool):
    # Bug: the setup card never shown on a fresh install, or never going away.
    c = pool("combo")
    assert c.get("/api/state").json()["setup_done"] is False
    configure(c, equipment={"setup_done": True})
    assert c.get("/api/state").json()["setup_done"] is True
    c.post("/api/config/reset", json={})
    assert c.get("/api/state").json()["setup_done"] is False


def test_light_setting_must_be_a_light(pool):
    # Bug: "Light guests control" saved as a pump or a circuit, giving guests a switch
    # the toggle rules would refuse.
    c = pool("full")
    for key in ("pool_pump", "aux_4", "aux_99"):
        d = c.get("/api/config").json()
        d["equipment"]["light"] = key
        r = c.put("/api/config", json=d)
        assert r.status_code == 422 and r.json()["detail"].startswith("equipment.light")


@pytest.mark.parametrize("kind", POOLS)
def test_every_pretend_pool_can_save_its_defaults(pool, kind):
    # Bug: a mock whose defaults its own rules refuse, so setup can't be finished on it.
    c = pool(kind)
    configure(c)
    s = c.get("/api/state").json()
    assert s["connected"] and s["has"]["cover"] is (kind == "full")
    sim = c.post("/api/simulator", json={"cover": "open"})
    assert sim.status_code == (200 if kind == "full" else 409)
