"""Pools other than the one this was built for: no hot tub, no heater, one heater, only
a heat pump. Each test names the bug it would catch."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.backends.base import BackendError
from app.backends.iaqualink import IAqualinkBackend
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


@pytest.mark.parametrize("label", [
    "JET PUMP", "Spa Jet Pmp", "Jet Vac", "Leaf Blower", "Waterfall Pump", "Cascade Cleaner", "Waterfall Lights",
    "Grotto Light", "Spillover Heater", "Spill Htr", "Waterfall Valve"])
def test_equipment_named_after_water_is_never_suggested(label):
    # Bug: "Jet Pump" handed to guests as "Bubbles", or "Spillover Heater" as
    # "Spillover", before anybody has been through setup.
    assert suggest(("aux_5", label, "aux")) == {}


def test_a_scene_is_only_suggested_for_the_spillover():
    # Bug: a scene called "Waterfall Party" (which may start pumps and heaters) given
    # to guests without the owner asking.
    assert suggest(("onetouch_2", "Waterfall Party", "scene"), ("onetouch_3", "Spa Jets", "scene")) == {}
    assert suggest(("onetouch_1", "Spillover + Heat", "scene"), ("onetouch_2", "Spillover Party", "scene")) == {}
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


# ---- found in review -------------------------------------------------------------------

def raw_client(cloud, path=None, settle=45):
    """The real backend on a fake cloud, with the settle overlay on."""
    svc = PoolService(asyncio.run(make_backend(cloud)), poll_seconds=3600, settle_seconds=settle,
                      stale_retry_seconds=0, config=ConfigStore(path) if path else None)
    c = TestClient(create_app(svc, OwnerGate(PIN, b"secret")))
    c.__enter__()
    assert c.post("/api/advanced/unlock", json={"pin": PIN}).status_code == 200
    return c


def refresh(c):
    c.portal.call(c.app.state.svc._refresh)


def test_old_toggle_keeps_its_lock_by_the_panels_name_for_the_circuit(tmp_path):
    # Bug: a toggle re-created as "Rock Slide" on the Wtr Feature circuit was locked by
    # the old version (it went by the circuit) and silently unlocked by the upgrade.
    # The other half: a cleaner, never locked, becoming locked.
    path = tmp_path / "c.json"
    path.write_text(json.dumps({**OLD_DOC, "guest_toggles": [
        {"id": "rock_slide", "key": "aux_3", "label": "Rock Slide", "modes": ["pool"], "conflicts": []},
        {"id": "robot", "key": "aux_4", "label": "Robot", "modes": ["pool"], "conflicts": []}]}))
    c = open_client(MockBackend(), path)  # aux_3 "Wtr Feature", aux_4 "Cleaner"; cover closed
    try:
        locks = {t["id"]: t["lock_when_covered"] for t in c.get("/api/config").json()["guest_toggles"]}
        assert locks == {"rock_slide": True, "robot": False}
        assert c.post("/api/toggle", json={"id": "rock_slide", "on": True}).status_code == 409
        assert c.post("/api/toggle", json={"id": "robot", "on": True}).status_code == 200
    finally:
        c.__exit__(None, None, None)


def test_a_cover_that_stops_reporting_keeps_the_lock(pool):
    # Bug: one blank cover reading letting guests run the waterfall onto a closed cover.
    c = pool("full")
    assert c.post("/api/toggle", json={"id": "water_features", "on": True}).status_code == 409
    c.backend.home["cover_pool"] = ""
    r = c.post("/api/toggle", json={"id": "water_features", "on": True})
    assert r.status_code == 409 and "isn't reporting the cover" in r.json()["detail"]
    s = c.get("/api/state").json()
    assert s["has"]["cover"] is True and s["pool"]["cover"] == "unknown"
    assert not sent(c)


def test_naming_the_light_already_in_use_doesnt_toggle_it_off():
    # Bug: On, then saving the same light in Settings, then On again (the cloud still
    # saying off) sent a second toggle, which turned it off.
    cloud = FakeCloud(chill=False)
    c = raw_client(cloud)
    try:
        key = c.app.state.svc.backend.switch_keys()["light"]
        svc = c.app.state.svc
        svc._note_guest("light", True)  # just switched on; the cloud hasn't caught up
        configure(c, equipment={"light": key})
        refresh(c)
        assert svc.backend.light_key == key and svc._pending_guest("light") is True
        cloud.sent.clear()
        assert c.post("/api/light", json={"on": True}).status_code == 200
        assert commands(cloud) == []
    finally:
        c.__exit__(None, None, None)


@pytest.mark.parametrize("blank,mode", [("pool_heater", "pool"), ("spa_heater", "spa")])
def test_a_heater_output_the_panel_leaves_blank_gets_no_commands(blank, mode):
    # Bug: one heater output present counted for both, so guests could toggle the one
    # the panel doesn't have; or Hot Tub On refusing to run at all without it.
    cloud = FakeCloud(chill=False)
    cloud._home(blank)[blank] = ""
    c = raw_client(cloud, settle=0)
    try:
        if mode == "spa":
            assert c.post("/api/mode", json={"mode": "spa"}).status_code == 200
        assert c.get("/api/state").json()["temp_control"]["options"] in ([], ["off", "maintain"])
        assert c.post("/api/temp_control", json={"setting": "high_heat"}).status_code == 409
        assert not any(blank in str(x) for x in commands(cloud))
    finally:
        c.__exit__(None, None, None)


def test_no_heater_saved_while_hot_tub_on_is_running(pool):
    # Bug: the steps chosen when the run started, so a heater the owner just said isn't
    # there was lit anyway.
    c = pool("full")
    svc, backend = c.app.state.svc, c.backend
    real = backend.set_switch

    async def set_switch(name, on):
        await real(name, on)
        if name == "spa_mode":
            cfg = svc.app_config().model_copy(deep=True)
            cfg.equipment.heater = False
            svc.config.save(cfg, cfg.version)

    backend.set_switch = set_switch
    assert c.post("/api/mode", json={"mode": "spa"}).status_code == 200
    assert backend.state.spa_mode is True and backend.state.spa_heater is False


def test_limits_saved_without_a_chiller_never_advertise_an_empty_range(tmp_path):
    # Bug: limits saved when no chiller was known (or before one was added) offering
    # heat 85-81, every set point refused, and Maintain writing 81, below the lowest.
    path = tmp_path / "c.json"
    path.write_text(json.dumps({**OLD_DOC, "limits": {**OLD_DOC["limits"], "pool_heat_min": 85, "pool_chill_max": 86}}))
    c = open_client(MockBackend(), path)
    try:
        p = c.get("/api/state").json()["pool"]
        assert p["heat_min"] <= p["heat_max"] and p["chill_min"] <= p["chill_max"]
        r = c.post("/api/pool/setpoints", json={"heat_set": p["heat_min"], "chill_set": p["chill_max"]})
        assert r.status_code == 200
        c.post("/api/temp_control", json={"setting": "off"})
        assert c.post("/api/temp_control", json={"setting": "maintain"}).status_code == 200
        assert c.app.state.svc.backend.state.pool_heat_set >= 85
    finally:
        c.__exit__(None, None, None)


def test_all_limit_rules_count_until_the_panel_has_answered(pool):
    # Bug: saving while iAqualink is down skipping the chill and High Heat rules.
    c = pool("full")
    c.app.state.svc.updated_at = None
    c.app.state.svc.detected = Detected()
    for bad in ({"pool_chill_max": 76}, {"pool_high_heat_max": 80}):
        d = c.get("/api/config").json()
        d["limits"].update(bad)
        assert c.put("/api/config", json=d).status_code == 422


def test_a_running_heater_can_be_turned_down_on_a_pool_without_one(pool):
    # Bug: the page offering the set temperature and the server refusing it.
    c = pool("pool_only", heater=False)
    c.backend.state.pool_heater = True
    refresh(c)
    assert tc(c)["set_temp"] is True
    assert c.post("/api/pool/setpoints", json={"heat_set": 78}).status_code == 200


def test_one_bad_field_doesnt_bring_the_heater_back(tmp_path):
    # Bug: a typo in a hand-edited file dropping "no heater" and the owner's limits, so
    # guests are offered a heater again at the default temperatures.
    path = tmp_path / "c.json"
    path.write_text(json.dumps({
        **OLD_DOC, "equipment": {"spa": True, "heater": False, "light": None, "setup_done": True},
        "limits": {**OLD_DOC["limits"], "spa_max": 98},
        "guest_toggles": [{"id": "x", "key": "aux_2", "label": "", "modes": ["spa"]}]}))
    store = ConfigStore(path)
    cfg = store.current(Detected())
    assert not store.saved and cfg.equipment.heater is False and cfg.limits.spa_max == 98
    assert cfg.equipment.setup_done is False
    store.reset()
    assert store.current(Detected()).equipment.heater is True


def test_a_page_from_before_equipment_cant_save_over_it(pool):
    # Bug: a page still open across the upgrade saving settings without `equipment`,
    # which put the heater back.
    c = pool("pool_only", heater=False)
    d = c.get("/api/config").json()
    del d["equipment"]
    assert c.put("/api/config", json=d).status_code == 409
    assert c.get("/api/config").json()["equipment"]["heater"] is False


def test_serial_can_be_the_ending_discover_prints():
    # Bug: discover shows only the last 4 characters, which the app then refused, so an
    # account with two systems couldn't pick the second.
    class Account:
        """Stands in for the library's client: an account with three systems."""

        async def login(self): ...

        async def get_systems(self):
            return {k: SimpleNamespace(serial=k, name=k, type="iaqua", _parse_home_response=None,
                                       _parse_devices_response=None, _parse_onetouch_response=None)
                    for k in ("AAA1111", "BBB2222", "CCC2222")}

    def picked(serial):
        b = IAqualinkBackend("user", "pw", serial)
        b.client = Account()
        asyncio.run(b._connect())
        return b.system.serial

    assert picked("1111") == picked("AAA1111") == "AAA1111"
    assert picked("CCC2222") == "CCC2222"
    for unclear in ("2222", "111"):  # two systems end like that; too short to mean one
        with pytest.raises(BackendError, match="no iaqua system"):
            picked(unclear)


# ---- features by mode, and what the hot tub is called -------------------------------------

def test_features_of_the_other_mode_can_only_be_turned_off(pool):
    # Bug: all features are on the page now, so a stale page (or a direct request) could
    # start the waterfall while the hot tub runs; or bubbles left on can't be stopped.
    c = pool("full")
    c.backend.home["cover_pool"] = "0"
    toggle = lambda tid, on: c.post("/api/toggle", json={"id": tid, "on": on})
    r = toggle("bubbles", True)
    assert r.status_code == 409 and r.json()["detail"] == "Bubbles is disabled while the hot tub is off"
    c.backend.state.spa_mode = True
    r = toggle("water_features", True)
    assert r.status_code == 409 and "while the hot tub is on" in r.json()["detail"]
    assert toggle("bubbles", True).status_code == 200
    c.backend.state.spa_mode = False
    assert toggle("bubbles", False).status_code == 200
    assert c.backend.extra["aux_2"] is False


def test_spa_name_is_used_in_messages_and_only_the_two_are_accepted(pool):
    # Bug: an owner who picked "Spa" still getting "hot tub" in the server's messages.
    c = pool("full")
    assert c.get("/api/state").json()["spa_name"] == "Hot Tub"
    configure(c, equipment={"spa_name": "Spa"})
    assert c.get("/api/state").json()["spa_name"] == "Spa"
    assert c.post("/api/toggle", json={"id": "bubbles", "on": True}).json()["detail"].endswith("while the spa is off")
    d = c.get("/api/config").json()
    d["equipment"]["spa_name"] = "Jacuzzi"
    assert c.put("/api/config", json=d).status_code == 422


# ---- is the heat pump also a chiller? ----------------------------------------------------

def test_no_chiller_hides_chill_and_heat_alone_can_be_set(pool):
    # Bug: the owner says the heat pump can't chill, but guests still get a Chill
    # temperature, or every Heat change is refused with "chill_set is required".
    c = pool("full")
    assert c.get("/api/state").json()["pool"]["chill_supported"] is True  # unanswered: the panel's word
    configure(c, equipment={"chiller": False})
    s = c.get("/api/state").json()
    assert s["pool"]["chill_supported"] is False and s["pool"]["chill_set"] is None
    assert s["has"]["chill"] is False and s["has"]["panel_chill"] is True
    assert c.post("/api/pool/setpoints", json={"heat_set": 80}).status_code == 200
    assert c.backend.state.pool_heat_set == 80
    r = c.post("/api/pool/setpoints", json={"heat_set": 80, "chill_set": 90})
    assert r.status_code == 409 and r.json()["detail"] == "this pool has no chiller"


def test_hidden_chill_set_point_stays_above_heat(pool):
    # Bug: "No" by mistake on a real chiller: guests raise Heat past the Chill nobody
    # sees any more, and the heat pump heats and chills against itself.
    c = pool("full")
    configure(c, equipment={"chiller": False}, limits={"pool_heat_max": 104, "pool_high_heat_max": 104})
    assert c.backend.state.pool_chill_set == 90
    assert c.post("/api/pool/setpoints", json={"heat_set": 84}).status_code == 200
    assert c.backend.state.pool_chill_set == 90  # already far enough above: left alone
    top = c.get("/api/state").json()["pool"]["heat_max"]
    assert top == 99  # 104 less the spread, so there is room for it
    assert c.post("/api/pool/setpoints", json={"heat_set": top + 1}).status_code == 409
    assert c.post("/api/pool/setpoints", json={"heat_set": top}).status_code == 200
    assert (c.backend.state.pool_heat_set, c.backend.state.pool_chill_set) == (99, 104)


def test_maintain_without_a_chiller_goes_by_the_heat_limit_only(pool):
    # Bug: switching to Maintain lowering Heat to fit under a Chill limit the owner
    # can't see (92 - 5 = 87 here), though their highest Heat is 95.
    c = pool("full")
    configure(c, equipment={"chiller": False}, limits={"pool_heat_max": 95})
    c.backend.state.pool_heat_set, c.backend.state.pool_chill_set = 99, 104
    assert c.post("/api/temp_control", json={"setting": "high_heat"}).status_code == 200
    assert c.post("/api/temp_control", json={"setting": "maintain"}).status_code == 200
    assert (c.backend.state.pool_heat_set, c.backend.state.pool_chill_set) == (95, 104)


def test_chiller_on_a_panel_without_a_chill_set_point_keeps_heat_working(pool):
    # Bug: "Yes" on a panel with no chill set point showing a dead Chill slider, or
    # refusing Heat because no chill temperature came with it.
    c = pool("heat_pump", chiller=True)
    assert c.get("/api/state").json()["pool"]["chill_supported"] is False
    assert c.post("/api/pool/setpoints", json={"heat_set": 82}).status_code == 200


def test_heat_pump_that_only_heats_is_just_heat(pool):
    # Bug: "Maintain" still on the button of a heat-pump-only pool whose owner said it
    # can't chill; or a chill limit they can't see blocking Save.
    c = pool("full", heater=False, chiller=False)
    assert tc(c)["labels"]["maintain"] == "Heat"
    configure(c, limits={"pool_heat_min": 89, "pool_heat_max": 95})  # + spread 5 > chill 92


def test_discover_wrong_password_is_a_message_not_a_traceback(monkeypatch, capsys):
    # Bug: a new user runs `python -m app.discover` with the .env.example placeholder login
    # and gets a library stack trace instead of being told the login was rejected.
    import app.discover as discover
    from iaqualink.exception import AqualinkServiceUnauthorizedException

    class Rejecting:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            raise AqualinkServiceUnauthorizedException("401")

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(discover, "AqualinkClient", Rejecting)
    monkeypatch.setenv("IAQUALINK_USERNAME", "you@example.com")
    monkeypatch.setenv("IAQUALINK_PASSWORD", "change-me")
    assert asyncio.run(discover.main()) == 1
    assert "rejected the username/password" in capsys.readouterr().err
