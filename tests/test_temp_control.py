"""Temp Control (Off / Maintain / High Heat) and the pool-cover lock on Spillover and
Water Features. Each test names the bug it would catch."""
import json

import pytest
from fastapi.testclient import TestClient

from app import equipment
from app.backends.base import BackendError
from app.backends.mock import MockBackend
from app.config_store import ConfigStore
from app.main import create_app
from app.service import PoolService


@pytest.fixture
def backend():
    b = MockBackend()
    b.home["cover_pool"] = "0"  # open: these tests opt into the cover explicitly
    return b


def make_client(backend, tmp_path=None, **kw):
    store = ConfigStore(tmp_path / "config.json") if tmp_path else None
    svc = PoolService(backend, poll_seconds=3600, settle_seconds=0, config=store, **kw)
    return TestClient(create_app(svc))


@pytest.fixture
def client(backend, tmp_path):
    with make_client(backend, tmp_path) as c:
        yield c


def heat_calls(backend):
    """Heat-source commands only, in order."""
    out = []
    for c in backend.calls:
        if c[0] == "set_switch" and c[1] in ("pool_heater", "spa_heater"):
            out.append((c[1], c[2]))
        elif c[0] == "adv_set_switch" and c[1] == "heatpump":
            out.append(("heatpump", c[2]))
    return out


def tc(client):
    """Temp Control as the page sees it, read after a fresh poll of the backend
    (tests change the mock panel between calls; the service polls hourly here)."""
    client.portal.call(client.app.state.svc._refresh)
    return client.get("/api/state").json()["temp_control"]


def set_tc(client, setting):
    return client.post("/api/temp_control", json={"setting": setting})


class TestDerivedSetting:
    def test_pool_heater_on_reads_as_high_heat(self, client, backend):
        # Bug: the heat pump (also on) wins, so the guest sees Maintain while the gas
        # heater is burning.
        backend.state.pool_heater = True
        assert tc(client)["setting"] == "high_heat"

    def test_heat_pump_alone_reads_as_maintain(self, client, backend):
        backend.extra["heatpump"] = True
        assert tc(client)["setting"] == "maintain"

    def test_nothing_on_reads_as_off(self, client, backend):
        backend.extra["heatpump"] = False
        assert tc(client)["setting"] == "off"

    def test_spa_mode_offers_only_off_and_high_heat_from_the_spa_heater(self, client, backend):
        # Bug: in spa mode the heat pump (left on from pool mode) shows as Maintain,
        # an option the hot tub doesn't have.
        backend.state.spa_mode = True
        backend.extra["heatpump"] = True
        t = tc(client)
        assert t["options"] == ["off", "high_heat"]
        assert t["setting"] == "off"
        backend.state.spa_heater = True
        assert tc(client)["setting"] == "high_heat"


class TestMaintainRules:
    def test_refused_below_60_air(self, client, backend):
        # Bug: the UI greys Maintain out but the server still runs the heat pump in
        # cold air.
        backend.extra["heatpump"] = False
        backend.state.air_temp = 59
        assert tc(client)["maintain_blocked"] == "air"
        r = set_tc(client, "maintain")
        assert r.status_code == 409
        assert heat_calls(backend) == []

    def test_allowed_at_exactly_60(self, client, backend):
        # Bug: an off-by-one (> instead of >=) refuses Maintain at 60°.
        backend.extra["heatpump"] = False
        backend.state.air_temp = 60
        assert tc(client)["maintain_blocked"] is None
        assert set_tc(client, "maintain").status_code == 200
        assert heat_calls(backend) == [("heatpump", True)]

    def test_refused_without_an_air_reading(self, client, backend):
        # Bug: a missing air sensor treated as warm enough.
        backend.extra["heatpump"] = False
        backend.state.air_temp = None
        assert set_tc(client, "maintain").status_code == 409
        assert heat_calls(backend) == []

    def test_celsius_panel_air_is_converted(self, client, backend):
        # Bug: a °C panel's 20° air compared with 60, so Maintain is never allowed.
        backend.extra["heatpump"] = False
        backend.state.unit = "C"
        backend.state.air_temp = 20  # 68°F
        assert tc(client)["maintain_blocked"] is None
        backend.state.air_temp = 15  # 59°F
        assert tc(client)["maintain_blocked"] == "air"

    def test_refused_in_spa_mode(self, client, backend):
        backend.state.spa_mode = True
        backend.extra["heatpump"] = False
        assert set_tc(client, "maintain").status_code == 409
        assert heat_calls(backend) == []

    def test_unknown_setting_is_refused(self, client, backend):
        assert set_tc(client, "boost").status_code == 409
        assert backend.calls == [c for c in backend.calls if c[0] not in ("set_switch", "adv_set_switch")]


class TestApply:
    def test_pool_high_heat_turns_heat_pump_off_before_pool_heater_on(self, client, backend):
        # Bug: High Heat leaves the heat pump running alongside the gas heater, or
        # lights the spa heater in pool mode.
        backend.extra["heatpump"] = True
        r = set_tc(client, "high_heat")
        assert r.status_code == 200
        assert heat_calls(backend) == [("heatpump", False), ("pool_heater", True)]
        assert r.json()["temp_control"]["setting"] == "high_heat"

    def test_maintain_turns_gas_heater_off_then_heat_pump_on(self, client, backend):
        backend.state.pool_heater = True
        backend.extra["heatpump"] = False
        assert set_tc(client, "maintain").status_code == 200
        assert heat_calls(backend) == [("pool_heater", False), ("heatpump", True)]

    def test_off_turns_every_heat_source_off(self, client, backend):
        backend.state.pool_heater = backend.state.spa_heater = True
        backend.extra["heatpump"] = True
        assert set_tc(client, "off").status_code == 200
        assert sorted(heat_calls(backend)) == [("heatpump", False), ("pool_heater", False),
                                               ("spa_heater", False)]

    def test_never_resends_what_is_already_right(self, client, backend):
        # Bug: Jandy commands are toggles; re-sending "off" to an off heater turns it on.
        backend.extra["heatpump"] = False
        assert set_tc(client, "off").status_code == 200
        assert heat_calls(backend) == []

    def test_spa_high_heat_uses_the_spa_heater(self, client, backend):
        backend.state.spa_mode = True
        backend.extra["heatpump"] = False
        assert set_tc(client, "high_heat").status_code == 200
        assert heat_calls(backend) == [("spa_heater", True)]


class TestSetpointCaps:
    def test_high_heat_allows_pool_heat_up_to_99(self, client, backend):
        # Bug: High Heat still capped at the Maintain limit (92), so the gas heater
        # can't take the pool to the owner's 99.
        backend.state.pool_heater = True
        backend.extra["heatpump"] = False
        pool = client.get("/api/state").json()["pool"]
        assert pool["high_heat_max"] == 99 and pool["high_heat_chill_max"] == 104
        r = client.post("/api/pool/setpoints", json={"heat_set": 99, "chill_set": 104})
        assert r.status_code == 200
        # Spread-valid pair (105 is above the panel's 104, so use a no-chill panel
        # to make the cap the only reason).
        backend.state.pool_chill_set = None
        r = client.post("/api/pool/setpoints", json={"heat_set": 100})
        assert r.status_code == 409 and "between 82 and 99" in r.json()["detail"]

    def test_hot_tub_high_heat_does_not_lift_the_pool_cap(self, client, backend):
        # Bug: in spa mode the spa heater reads as High Heat, so pool set points get
        # the 99 cap during the soak and end up under the heat pump afterwards.
        backend.state.spa_mode = backend.state.spa_heater = True
        r = client.post("/api/pool/setpoints", json={"heat_set": 95, "chill_set": 100})
        assert r.status_code == 409

    def test_old_settings_with_a_high_pool_heat_max_still_load(self):
        # Bug: a file saved before pool_high_heat_max existed, with pool_heat_max
        # above 99, fails the new rule and the owner's whole settings are dropped.
        from app.config_store import LimitsDoc, limit_problems
        doc = LimitsDoc(spa_min=80, spa_max=103, pool_heat_min=82, pool_heat_max=100,
                        pool_chill_max=104, min_spread=4)
        assert doc.pool_high_heat_max == 100
        assert not limit_problems(doc.to_limits())

    def test_maintain_keeps_the_92_cap(self, client, backend):
        # Bug: the High Heat cap leaks into Maintain (heat pump heating to 99).
        backend.extra["heatpump"] = True
        assert client.post("/api/pool/setpoints", json={"heat_set": 95, "chill_set": 100}).status_code == 409

    def test_switching_to_maintain_brings_high_set_points_down(self, client, backend):
        # Bug: High Heat's 99 stays on the panel when Maintain starts the heat pump.
        backend.state.pool_heater = True
        backend.extra["heatpump"] = False
        backend.state.pool_heat_set, backend.state.pool_chill_set = 99, 104
        assert set_tc(client, "maintain").status_code == 200
        sp = [c for c in backend.calls if c[0] == "set_pool_setpoints"]
        assert sp == [("set_pool_setpoints", 87, 92)]
        assert backend.calls.index(sp[0]) < backend.calls.index(("adv_set_switch", "heatpump", True))

    def test_owner_limit_must_not_be_below_maintain_cap(self, client):
        # Bug: a High Heat cap below the Maintain cap saved, so High Heat allows less.
        from app.config_store import Limits, limit_problems
        assert limit_problems(Limits(pool_high_heat_max=90))


class TestHotTubRestore:
    def test_hot_tub_off_restores_the_pool_setting(self, client, backend):
        # Bug: after the hot tub, the pool is left on whatever the panel happens to
        # show instead of what the guest had before.
        backend.extra["heatpump"] = True  # Maintain
        assert client.post("/api/mode", json={"mode": "spa"}).status_code == 200
        backend.extra["heatpump"] = False  # changed at the panel, not by a guest
        backend.calls.clear()
        r = client.post("/api/mode", json={"mode": "pool"})
        assert r.status_code == 200
        assert ("heatpump", True) in heat_calls(backend)
        assert r.json()["temp_control"]["setting"] == "maintain"

    def test_guest_change_during_hot_tub_cancels_the_restore(self, client, backend):
        # Bug: the owner's rule — a Temp Control change while the hot tub is on means
        # nothing is restored — ignored, so Off in the hot tub turns Maintain back on.
        backend.extra["heatpump"] = True
        client.post("/api/mode", json={"mode": "spa"})
        assert set_tc(client, "off").status_code == 200  # heat pump and spa heater off
        backend.calls.clear()
        client.post("/api/mode", json={"mode": "pool"})
        assert ("heatpump", True) not in heat_calls(backend)
        assert tc(client)["setting"] == "off"

    def test_restore_survives_a_restart(self, backend, tmp_path):
        # Bug: the remembered setting lives only in memory, so a pod restart while
        # the hot tub runs loses it.
        backend.extra["heatpump"] = False
        backend.state.pool_heater = True  # High Heat
        with make_client(backend, tmp_path) as c:
            c.post("/api/mode", json={"mode": "spa"})
        assert json.loads((tmp_path / "temp_control.json").read_text()) == {
            "restore": {"pool_heater": True, "heatpump": False}}
        backend.state.pool_heater = False
        with make_client(backend, tmp_path) as c:
            c.post("/api/mode", json={"mode": "pool"})
        assert ("pool_heater", True) in heat_calls(backend)
        assert not (tmp_path / "temp_control.json").exists()

    def test_hot_tub_off_from_pool_mode_does_not_apply_a_leftover(self, client, backend, tmp_path):
        # Bug: a remembered setting from a Hot Tub On that never reached spa mode is
        # applied by a later Hot Tub Off pressed in pool mode.
        (tmp_path / "temp_control.json").write_text(
            '{"restore": {"pool_heater": true, "heatpump": false}}')
        backend.extra["heatpump"] = False
        with make_client(backend, tmp_path) as c:
            c.post("/api/mode", json={"mode": "pool"})
        assert heat_calls(backend) == []

    def test_gas_heater_and_heat_pump_both_on_come_back_both_on(self, client, backend):
        # Bug: the remembered state squashed to "High Heat", so Hot Tub Off turned off
        # a heat pump the owner runs alongside the gas heater.
        backend.state.pool_heater = True
        backend.extra["heatpump"] = True
        client.post("/api/mode", json={"mode": "spa"})
        backend.calls.clear()
        client.post("/api/mode", json={"mode": "pool"})
        assert ("heatpump", False) not in heat_calls(backend)
        assert backend.extra["heatpump"] is True and backend.state.pool_heater is True

    def test_second_hot_tub_on_keeps_the_first_saved_state(self, client, backend):
        # Bug: Hot Tub On pressed again while in spa overwrites the saved pool state
        # with the spa-time one, so Hot Tub Off doesn't put the pool back.
        backend.extra["heatpump"] = False
        client.post("/api/mode", json={"mode": "spa"})
        backend.extra["heatpump"] = True  # switched on at the panel during the soak
        client.post("/api/mode", json={"mode": "spa"})
        backend.calls.clear()
        client.post("/api/mode", json={"mode": "pool"})
        assert heat_calls(backend)[-1:] == [("heatpump", False)]

    def test_failed_hot_tub_on_leaves_nothing_to_restore(self, client, backend, tmp_path):
        # Bug: a Hot Tub On that stopped before spa mode keeps its saved state, and a
        # later Hot Tub Off (after spa was entered at the panel) applies the leftover.
        backend.extra["heatpump"] = False
        real = backend.set_switch

        async def boom(name, on):
            if name == "spa_mode":
                raise RuntimeError("cloud error")
            await real(name, on)
        backend.set_switch = boom
        assert client.post("/api/mode", json={"mode": "spa"}).status_code == 502
        backend.set_switch = real
        assert not (tmp_path / "temp_control.json").exists()
        backend.state.pool_heater = True  # owner lights it, then spa at the panel
        backend.state.spa_mode = True
        backend.calls.clear()
        client.post("/api/mode", json={"mode": "pool"})
        assert ("pool_heater", False) not in heat_calls(backend)

    def test_heat_pump_not_restored_in_cold_air(self, client, backend):
        # Bug: the restore bypasses the 60° rule and starts the heat pump in cold air.
        backend.extra["heatpump"] = True
        backend.state.air_temp = 70
        client.post("/api/mode", json={"mode": "spa"})
        backend.extra["heatpump"] = False
        backend.state.air_temp = 40
        backend.calls.clear()
        assert client.post("/api/mode", json={"mode": "pool"}).status_code == 200
        assert ("heatpump", True) not in heat_calls(backend)

    def test_corrupt_restore_file_is_ignored(self, backend, tmp_path):
        # Bug: a half-written file stops the app from starting.
        (tmp_path / "temp_control.json").write_text("{not json")
        with make_client(backend, tmp_path) as c:
            assert c.get("/api/state").status_code == 200


class TestCover:
    @pytest.mark.parametrize("raw,pos", [("1", "closed"), ("0", "open"), ("", None),
                                         (None, None), ("3", "partially_open"), ("2", "partially_open")])
    def test_cover_position_parsing(self, raw, pos):
        # Bug: an unknown cover code read as open, unlocking Spillover over a cover
        # that is partly closed.
        assert equipment.pool_cover({"cover_pool": raw}) == pos

    @pytest.mark.parametrize("raw,word", [("1", "closed"), ("3", "partially_open")])
    def test_spillover_and_water_features_locked_while_covered(self, backend, tmp_path, raw, word):
        # Bug: the page greys them out but the API still runs them under the cover.
        backend.home["cover_pool"] = raw
        with make_client(backend, tmp_path) as c:
            tg = {t["id"]: t for t in c.get("/api/state").json()["toggles"]}
            assert tg["spillover"]["cover_blocked"] == word
            assert tg["water_features"]["cover_blocked"] == word
            assert tg["bubbles"]["cover_blocked"] is None
            for tid in ("spillover", "water_features"):
                assert c.post("/api/toggle", json={"id": tid, "on": True}).status_code == 409
            assert c.post("/api/pool/spillover", json={"on": True}).status_code == 409
            assert c.post("/api/pool/water_features", json={"on": True}).status_code == 409
        assert not [x for x in backend.calls if x[0] == "set_switch"]

    def test_legacy_endpoint_locked_without_a_spillover_toggle(self, backend, tmp_path):
        # Bug: the fallback /api/pool/spillover path (default settings whose
        # Spillover / Water Features devices didn't resolve, so no such guest toggle)
        # skips the cover check.
        backend.home["cover_pool"] = "1"
        keys = backend.switch_keys()
        backend.switch_keys = lambda: {k: v for k, v in keys.items()
                                       if k not in ("spillover", "water_features")}
        with make_client(backend, tmp_path) as c:
            assert c.app.state.svc.app_config().toggle("spillover") is None
            assert c.post("/api/pool/spillover", json={"on": True}).status_code == 409
            assert c.post("/api/pool/water_features", json={"on": True}).status_code == 409
        assert not [x for x in backend.calls if x[0] == "set_switch"]

    def test_turning_off_under_the_cover_is_allowed(self, backend, tmp_path):
        # Bug: the lock also blocks the way out (water running when the cover closed).
        backend.home["cover_pool"] = "1"
        backend.state.spillover = True
        with make_client(backend, tmp_path) as c:
            assert c.post("/api/toggle", json={"id": "spillover", "on": False}).status_code == 200

    def test_open_cover_unlocks(self, client, backend):
        assert client.post("/api/toggle", json={"id": "spillover", "on": True}).status_code == 200

    def test_cover_lock_can_be_turned_off(self, backend, tmp_path):
        # Bug: POOL_COVER_HINT=0 (a panel whose cover reading is wrong) still locks.
        backend.home["cover_pool"] = "1"
        with make_client(backend, tmp_path, cover_hint=False) as c:
            assert c.post("/api/toggle", json={"id": "spillover", "on": True}).status_code == 200


class TestExpectedMode:
    @pytest.mark.parametrize("picked,spa", [("spa", False), ("pool", True)])
    def test_high_heat_picked_in_the_other_mode_is_refused(self, client, backend, picked, spa):
        # Bug: hot tub High Heat (no cost warning) tapped on an outdated page lights the
        # pool's gas heater, because the server applies it to whatever mode is on now.
        backend.state.spa_mode = spa
        r = client.post("/api/temp_control", json={"setting": "high_heat", "mode": picked})
        assert r.status_code == 409
        assert heat_calls(backend) == []

    @pytest.mark.parametrize("picked,spa,heater", [("spa", True, "spa_heater"), ("pool", False, "pool_heater")])
    def test_high_heat_in_the_right_mode_works(self, client, backend, picked, spa, heater):
        # Bug: the comparison is inverted, so every High Heat from the page is refused.
        backend.state.spa_mode = spa
        assert client.post("/api/temp_control", json={"setting": "high_heat", "mode": picked}).status_code == 200
        assert (heater, True) in heat_calls(backend)


class TestColdMaintain:
    """Opening the page while Maintain runs in air that's now too cold for it."""

    URL = "/api/temp_control/stop_cold_maintain"

    def stop(self, client):
        r = client.post(self.URL, json={})
        assert r.status_code == 200, r.text
        return r.json()

    def test_turns_the_heat_pump_off(self, client, backend):
        # Bug: the page says Maintain was turned off while the heat pump keeps running.
        backend.state.air_temp = 59
        s = self.stop(client)
        assert s["maintain_stopped"] is True
        assert s["temp_control"]["setting"] == "off"
        assert backend.extra["heatpump"] is False
        assert heat_calls(backend) == [("heatpump", False)]

    def test_second_page_gets_no_message(self, client, backend):
        # Bug: a second phone's request toggles the heat pump back on, or is told it
        # turned something off when it didn't.
        backend.state.air_temp = 59
        self.stop(client)
        assert self.stop(client)["maintain_stopped"] is False
        assert heat_calls(backend) == [("heatpump", False)]

    @pytest.mark.parametrize("air,unit", [(60, "F"), (78, "F"), (16, "C"), (None, "F")])
    def test_left_alone_when_not_too_cold(self, client, backend, air, unit):
        # Bug: off at exactly the minimum, a Celsius 16 (61F) read as 16F, or a missing
        # air reading treated as cold: a healthy pool loses its heat.
        backend.state.air_temp, backend.state.unit = air, unit
        assert self.stop(client)["maintain_stopped"] is False
        assert heat_calls(backend) == []

    @pytest.mark.parametrize("on", ["pool_heater", "spa_mode"])
    def test_only_stops_maintain(self, client, backend, on):
        # Bug: cold air cancels High Heat (the very thing the message recommends), or
        # switches pool equipment while the hot tub is running.
        backend.state.air_temp = 40
        setattr(backend.state, on, True)
        assert self.stop(client)["maintain_stopped"] is False
        assert heat_calls(backend) == []

    def test_decides_from_a_fresh_reading(self, client, backend):
        # Bug: the server trusts the last poll (cold) after the air has warmed up.
        backend.state.air_temp = 50
        assert tc(client)["maintain_blocked"] == "air"
        backend.state.air_temp = 65
        assert self.stop(client)["maintain_stopped"] is False

    def test_just_reading_the_state_switches_nothing(self, client, backend):
        # Bug: the rule moves into GET /api/state, so any monitor or link preview
        # turns off pool equipment.
        backend.state.air_temp = 40
        assert tc(client)["setting"] == "maintain"
        assert heat_calls(backend) == []

    def test_forgets_a_leftover_restore(self, client, backend, tmp_path):
        # Bug: a leftover "heat pump was on" survives, so a later Hot Tub Off turns
        # back on the heat pump that the cold turned off.
        backend.extra["heatpump"] = True
        client.post("/api/mode", json={"mode": "spa"})
        backend.state.spa_mode = False  # switched back at the panel, not from the page
        backend.state.air_temp = 50
        assert self.stop(client)["maintain_stopped"] is True
        assert not (tmp_path / "temp_control.json").exists()

    @pytest.mark.parametrize("broken", ["refused", "offline"])
    def test_failure_is_an_error_not_a_message(self, client, backend, broken):
        # Bug: the guest is told Maintain was turned off when the command failed or the
        # panel is offline, and the heat pump keeps running.
        backend.state.air_temp = 50
        if broken == "offline":
            backend.state.connected = False
        else:
            async def boom(key, on):
                raise BackendError("no answer")
            backend.adv_set_switch = boom
        assert client.post(self.URL, json={}).status_code == 502
        assert backend.extra["heatpump"] is True

    def test_refused_from_another_site(self, client, backend):
        # Bug: no body to validate, so a plain form on any web page could post it.
        backend.state.air_temp = 40
        assert client.post(self.URL, json={}, headers={"Origin": "http://evil.example"}).status_code == 403
        assert client.post(self.URL, content="", headers={"content-type": "text/plain"}).status_code == 415
        assert heat_calls(backend) == []


class TestPoolHighHeatOff:
    """The owner's "Allow high heat in pool mode" setting, turned off."""

    @pytest.fixture(autouse=True)
    def high_heat_off(self, client):
        cfg = client.app.state.svc.app_config().model_copy(deep=True)
        cfg.temp_control.pool_high_heat = False
        client.app.state.svc.config.save(cfg, cfg.version)

    def test_refused_and_not_offered_for_the_pool(self, client, backend):
        # Bug: only the button is hidden, so an already open page (or the API) still
        # lights the pool's gas heater.
        assert tc(client)["options"] == ["off", "maintain"]
        assert set_tc(client, "high_heat").status_code == 409
        assert heat_calls(backend) == []

    def test_hot_tub_high_heat_still_works(self, client, backend):
        # Bug: the setting takes High Heat away from the hot tub too, leaving it cold.
        backend.state.spa_mode = True
        assert tc(client)["options"] == ["off", "high_heat"]
        assert set_tc(client, "high_heat").status_code == 200
        assert ("spa_heater", True) in heat_calls(backend)

    def test_a_running_pool_heater_is_shown_and_can_be_turned_off(self, client, backend):
        # Bug: High Heat vanishes while the heater burns, so nothing on the page shows it.
        backend.state.pool_heater = True
        s = tc(client)
        assert s["setting"] == "high_heat" and "high_heat" in s["options"]
        assert set_tc(client, "off").status_code == 200
        assert tc(client)["options"] == ["off", "maintain"]

    def test_hot_tub_off_does_not_relight_the_pool_heater(self, client, backend):
        # Bug: High Heat comes back through the Hot Tub Off restore.
        backend.state.pool_heater = True
        client.post("/api/mode", json={"mode": "spa"})
        backend.state.pool_heater = False
        backend.calls.clear()
        assert client.post("/api/mode", json={"mode": "pool"}).status_code == 200
        assert ("pool_heater", True) not in heat_calls(backend)


    def test_hot_tub_off_leaves_the_owners_pool_heater_alone(self, client, backend):
        # Bug: a guest's Hot Tub On and Off puts out the pool heater the owner lit from
        # Advanced, though Settings says it stays on until someone turns it off.
        backend.state.pool_heater = True
        client.post("/api/mode", json={"mode": "spa"})
        client.post("/api/mode", json={"mode": "pool"})
        assert backend.state.pool_heater is True


def test_settings_saved_before_the_high_heat_setting_still_load(tmp_path):
    # Bug: the new section is required, so an existing settings file is thrown away on
    # upgrade, or loads with High Heat turned off.
    store = ConfigStore(tmp_path / "c.json")
    cfg = store.current({})
    store.save(cfg, cfg.version)
    doc = json.loads((tmp_path / "c.json").read_text())
    del doc["temp_control"]
    doc["limits"]["spa_max"] = 101
    (tmp_path / "c.json").write_text(json.dumps(doc))
    again = ConfigStore(tmp_path / "c.json")
    assert again.saved and again.current({}).limits.spa_max == 101
    assert again.current({}).temp_control.pool_high_heat is True
