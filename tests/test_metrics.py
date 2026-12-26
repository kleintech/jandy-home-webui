"""/metrics (Prometheus) and the idle poll that feeds it. Each test names the bug it
would catch."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from app.backends.base import BackendError
from app.backends.mock import MockBackend
from app import metrics
from app.main import create_app
from app.service import PoolService
from tests.test_pool_types import configure, open_client


def samples(text: str) -> dict[str, float]:
    """{'name{labels}': value} for every sample line."""
    out = {}
    for line in text.splitlines():
        if line and not line.startswith("#"):
            key, value = line.rsplit(" ", 1)
            out[key] = float(value)
    return out


@pytest.fixture
def clock(monkeypatch):
    import app.service as service

    t = {"now": 1000.0}
    monkeypatch.setattr(service.time, "monotonic", lambda: t["now"])
    return t


def make(backend=None, **kw):
    backend = backend or MockBackend()
    refreshes = []
    orig = backend.refresh

    async def counting():
        refreshes.append(1)
        return await orig()

    backend.refresh = counting
    return PoolService(backend, **{"poll_seconds": 15, "idle_seconds": 60, **kw}), refreshes


def scrape(svc):
    with TestClient(create_app(svc)) as c:
        r = c.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain; version=0.0.4")
    return samples(r.text)


class TestReadings:
    def test_pool_mode_reports_pool_water_air_set_points_and_equipment(self):
        # Bug: the scrape missing the readings the dashboard graphs, or under other names.
        m = scrape(make()[0])
        assert m["jandy_up"] == 1
        assert m['jandy_water_temperature{body="pool",unit="F"}'] == 84
        assert m['jandy_air_temperature{unit="F"}'] == 78
        assert m['jandy_set_point{set_point="spa",unit="F"}'] == 101
        assert m['jandy_set_point{set_point="pool_heat",unit="F"}'] == 84
        assert m['jandy_equipment_on{equipment="filter_pump"}'] == 1
        assert m['jandy_equipment_on{equipment="spa_mode"}'] == 0

    def test_spa_reading_left_out_in_pool_mode(self):
        # Bug: graphing the hot tub's last reading (the mock keeps 97) while no water
        # flows through it, a flat line that looks real.
        m = scrape(make()[0])
        assert not any('body="spa"' in k for k in m)

    def test_spa_mode_reports_spa_water_not_pool(self):
        # Bug: in spa mode the valves send the water to the hot tub, so the pool
        # sensor reads hot tub water; recording it as the pool's spikes the pool graph.
        backend = MockBackend()
        backend.state.spa_mode = True
        m = scrape(make(backend)[0])
        assert m['jandy_water_temperature{body="spa",unit="F"}'] == 97
        assert not any('body="pool"' in k for k in m)

    def test_pump_off_reports_no_water_temperature(self):
        # Bug: the sensor sits in still pipe with the pump off; its reading drifts to
        # the air temperature and would graph as the pool cooling down.
        backend = MockBackend()
        backend.state.filter_pump = False
        m = scrape(make(backend)[0])
        assert not any(k.startswith("jandy_water_temperature") for k in m)
        assert m['jandy_air_temperature{unit="F"}'] == 78

    def test_no_chill_set_point_when_owner_says_no_chiller(self, tmp_path):
        # Bug: a chill set point graphed for a pool the owner said can't chill (the
        # panel still reports one), unlike the page, which hides it.
        c = open_client(MockBackend(), tmp_path / "c.json")
        configure(c, equipment={"chiller": False})
        m = samples(c.get("/metrics").text)
        c.__exit__(None, None, None)
        assert not any("pool_chill" in k for k in m)
        assert m['jandy_set_point{set_point="pool_heat",unit="F"}'] == 84


class TestHeatPump:
    def test_heat_pump_on_and_its_mode_are_reported(self):
        # Bug: the heat pump left out, so the dashboard can't mark when it heated or
        # chilled the pool (the mock's full pool has one, on, in heat mode).
        m = scrape(make()[0])
        assert m['jandy_equipment_on{equipment="heat_pump"}'] == 1
        assert m['jandy_heat_pump_mode{mode="heat"}'] == 1
        assert m['jandy_heat_pump_mode{mode="chill"}'] == 0

    def test_chill_mode_is_reported_as_chill(self):
        # Bug: a chilling heat pump marked as heating (mode read wrong or not at all).
        backend = MockBackend()
        backend.hp_mode = "chill"
        m = scrape(make(backend)[0])
        assert m['jandy_heat_pump_mode{mode="chill"}'] == 1
        assert m['jandy_heat_pump_mode{mode="heat"}'] == 0

    def test_heat_pump_off_reads_zero(self):
        # Bug: reporting the heat pump as on whenever the panel has one.
        backend = MockBackend()
        backend.extra["heatpump"] = False
        m = scrape(make(backend)[0])
        assert m['jandy_equipment_on{equipment="heat_pump"}'] == 0

    def test_pool_without_heat_pump_has_no_heat_pump_series(self):
        # Bug: an always-off heat pump row and mode for a pool that has none.
        m = scrape(make(MockBackend(pool="combo"))[0])
        assert not any("heat_pump" in k for k in m)

    def test_heat_pump_that_cannot_chill_has_no_mode(self):
        # Bug: a mode series for a heat pump the panel gives no mode (it can't chill),
        # e.g. an empty mode read as one; with no mode, its runs are marked as heating.
        m = scrape(make(MockBackend(pool="heat_pump"))[0])
        assert m['jandy_equipment_on{equipment="heat_pump"}'] == 1
        assert not any(k.startswith("jandy_heat_pump_mode") for k in m)

    def test_chilling_is_chilling_even_when_owner_says_no_chiller(self, tmp_path):
        # Bug: gating the mode on the owner's chiller setting; a pool chilling anyway
        # would then have no mode and be marked as heating.
        backend = MockBackend()
        backend.hp_mode = "chill"
        c = open_client(backend, tmp_path / "c.json")
        configure(c, equipment={"chiller": False})
        m = samples(c.get("/metrics").text)
        c.__exit__(None, None, None)
        assert m['jandy_heat_pump_mode{mode="chill"}'] == 1

    def test_mode_read_whatever_its_case(self):
        # Bug: a panel sending "Chill" losing the mode, so chilling is marked as heating.
        svc, _ = make()
        asyncio.run(svc._refresh())
        svc.panel_snap.advanced = {**svc.panel_snap.advanced,
                                   "heatpump": {**svc.panel_snap.advanced["heatpump"], "mode": "Chill"}}
        m = samples(metrics.render(svc))
        assert m['jandy_heat_pump_mode{mode="chill"}'] == 1

    def test_heat_pump_reads_the_panel_not_the_command(self):
        # Bug: just after the owner switches the heat pump off, the page trusts the
        # command for up to 20 s; graphing that marks it off before the panel says so.
        svc, _ = make()
        asyncio.run(svc._refresh())
        import time as _t
        svc._dev_commanded["heatpump"] = (False, _t.monotonic())
        asyncio.run(svc._refresh())
        assert svc.snap.advanced["devices"]["heatpump"]["on"] is False
        m = samples(metrics.render(svc))
        assert m['jandy_equipment_on{equipment="heat_pump"}'] == 1


class TestStale:
    def test_old_snapshot_reports_down_and_no_readings(self, clock):
        # Bug: with the cloud unreachable (or nobody polling), the last snapshot is
        # scraped every 30 s forever, a flat line no one can tell from real data.
        svc, _ = make(idle_poll_seconds=300)
        asyncio.run(svc._refresh())
        clock["now"] += 3 * 300 + 1
        m = samples(metrics.render(svc))
        assert m["jandy_up"] == 0
        assert not any(k.startswith(("jandy_water", "jandy_air", "jandy_set", "jandy_equipment")) for k in m)
        # Still says when the last good reading was, for an alert.
        assert "jandy_last_refresh_timestamp_seconds" in m

    def test_failed_refresh_does_not_count_as_fresh(self, clock):
        # Bug: a failing refresh resetting the age, so a dead cloud still looks up.
        svc, _ = make(idle_poll_seconds=300)
        asyncio.run(svc._refresh())
        good = svc.last_ok

        async def boom():
            raise BackendError("down")

        svc.backend.refresh = boom
        clock["now"] += 600
        with pytest.raises(BackendError):
            asyncio.run(svc._refresh())
        assert svc.last_ok == good

    def test_panel_offline_reports_down(self):
        # Bug: an offline panel (the cloud answers, the panel doesn't) scraped as up.
        backend = MockBackend()
        backend.state.connected = False
        m = scrape(make(backend)[0])
        assert m["jandy_up"] == 0


class TestPanelNotCommanded:
    def test_spa_reading_waits_for_the_panel_to_report_spa_mode(self):
        # Bug: right after Hot Tub On the page trusts the command (spa mode on) for up
        # to 20 s while the panel still reports pool mode; recording the spa sensor then
        # graphs a reading with no water reaching the spa.
        svc, _ = make()
        asyncio.run(svc._refresh())
        import time as _t
        svc._commanded["spa_mode"] = (True, _t.monotonic())
        asyncio.run(svc._refresh())
        assert svc.snap.spa_mode  # the page shows the commanded state
        m = samples(metrics.render(svc))
        assert not any('body="spa"' in k for k in m)
        assert m['jandy_equipment_on{equipment="spa_mode"}'] == 0

    def test_failed_refresh_reports_down_at_once(self, clock):
        # Bug: the cloud failing while readings still look fresh for 3 intervals.
        svc, _ = make(idle_poll_seconds=300)
        asyncio.run(svc._refresh())

        async def boom():
            raise BackendError("down")

        svc.backend.refresh = boom
        with pytest.raises(BackendError):
            asyncio.run(svc._refresh())
        assert samples(metrics.render(svc))["jandy_up"] == 0


class TestStaleWhileWatched:
    def test_watched_page_goes_stale_after_poll_seconds_not_idle_interval(self, clock):
        # Bug: with IDLE_POLL_SECONDS=300 and a guest watching, StaleData replies leave
        # 15 minutes of repeated readings instead of 45 s.
        svc, _ = make(idle_poll_seconds=300)
        asyncio.run(svc._refresh())
        svc._last_viewer = clock["now"]
        clock["now"] += 3 * 15 + 1
        svc._last_viewer = clock["now"]
        assert samples(metrics.render(svc))["jandy_up"] == 0


class TestScrapeIsNotAViewer:
    def test_scrapes_never_trigger_a_cloud_refresh_or_the_fast_poll(self, clock):
        # Bug: Prometheus scraping every 30 s counting as someone watching, so the
        # app polls iAqualink every POLL_SECONDS around the clock.
        svc, refreshes = make()
        with TestClient(create_app(svc)) as c:
            refreshes.clear()
            for _ in range(10):
                clock["now"] += 30
                assert c.get("/metrics").status_code == 200
            assert refreshes == []
            assert not svc._viewed_recently()


class TestIdlePoll:
    def run_loop(self, scraped=True, **kw):
        svc, refreshes = make(**kw)

        async def go():
            await svc.start()
            if scraped:
                svc.note_scrape()
            refreshes.clear()
            await asyncio.sleep(0.6)  # nobody watching
            n = len(refreshes)
            await svc.close()
            return n

        return asyncio.run(go())

    def test_refreshes_while_scraped_and_nobody_watches_at_the_idle_interval(self):
        # Bug: with nobody on the page, no readings at all, so the graph only has
        # data from when a guest happened to look. Real loop, short intervals.
        n = self.run_loop(poll_seconds=0.03, idle_seconds=0.05, idle_poll_seconds=0.2)
        assert 1 <= n <= 4  # ~0.6 / 0.2 (slack for a slow runner), not every 0.03 (~20)

    def test_no_background_polling_without_a_scraper(self):
        # Bug: every install without Prometheus (a plain Docker run) polling Jandy's
        # cloud around the clock for history nobody records.
        n = self.run_loop(scraped=False, poll_seconds=0.03, idle_seconds=0.05, idle_poll_seconds=0.2)
        assert n == 0

    def test_zero_turns_it_off_even_when_scraped(self):
        # Bug: IDLE_POLL_SECONDS=0 not honoured, so an owner can't stop it.
        n = self.run_loop(poll_seconds=0.03, idle_seconds=0.05, idle_poll_seconds=0)
        assert n == 0

    def test_get_metrics_counts_as_a_scrape(self):
        # Bug: the route not marking the scrape, so idle polling silently never starts
        # on Kubernetes (every other test calls note_scrape() directly).
        svc, _ = make(idle_poll_seconds=300)
        with TestClient(create_app(svc)) as c:
            assert not svc._scraped_recently()
            c.get("/metrics")
            assert svc._scraped_recently()

    def test_empty_value_means_off(self, monkeypatch):
        # Bug: "IDLE_POLL_SECONDS=" (meant as off) crashing startup with ValueError.
        import app.main as main
        seen = {}
        real = main.PoolService

        def spy(*a, **kw):
            seen.update(kw)
            return real(MockBackend(), poll_seconds=15)

        monkeypatch.setattr(main, "PoolService", spy)
        monkeypatch.setattr(main, "make_backend", lambda: MockBackend())
        monkeypatch.setenv("IDLE_POLL_SECONDS", "")
        with TestClient(create_app()):
            pass
        assert seen["idle_poll_seconds"] == 0

    def test_stops_once_the_scraper_goes_away(self, clock):
        # Bug: one curl of /metrics starting background polling forever.
        svc, _ = make(idle_poll_seconds=300)
        svc.note_scrape()
        assert svc._scraped_recently()
        clock["now"] += 901
        assert not svc._scraped_recently()

    def test_default_is_on_for_the_app(self, monkeypatch):
        # Bug: Kubernetes with Prometheus recording only while someone has the page
        # open, unless the owner finds and sets an extra variable.
        import app.main as main
        seen = {}
        real = main.PoolService

        def spy(*a, **kw):
            seen.update(kw)
            return real(MockBackend(), poll_seconds=15)

        monkeypatch.setattr(main, "PoolService", spy)
        monkeypatch.setattr(main, "make_backend", lambda: MockBackend())
        monkeypatch.delenv("IDLE_POLL_SECONDS", raising=False)
        with TestClient(create_app()):
            pass
        assert seen["idle_poll_seconds"] == 300

    def test_infinite_value_turns_it_off(self):
        # Bug: IDLE_POLL_SECONDS=inf making every old reading count as fresh forever.
        svc, _ = make(idle_poll_seconds=float("inf"))
        assert svc.idle_poll_seconds == 0

    def test_never_faster_than_poll_seconds(self):
        # Bug: IDLE_POLL_SECONDS=1 by mistake hammering the cloud harder while nobody
        # watches than while someone does.
        svc, _ = make(poll_seconds=15, idle_poll_seconds=1)
        assert svc.idle_poll_seconds == 15
