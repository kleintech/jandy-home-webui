"""The page's temperature history: what is asked of Prometheus, and what guests get back."""

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app import history as history_mod
from app.backends.mock import MockBackend
from app.history import History, HistoryUnavailable, queries
from app.main import create_app
from app.service import PoolService

NOW = 1_798_600_000


def matrix(*series):
    return {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": m, "values": v} for m, v in series]}}


class Prom:
    """Stands in for Prometheus: answers by which metric the query names."""

    def __init__(self):
        self.asked = []
        self.fail = None
        self.water = matrix(({"body": "pool"}, [[NOW, "54.04"], [NOW + 600, "NaN"]]),
                            ({"body": "spa"}, [[NOW, "99.96"]]))
        self.air = matrix(({}, [[NOW, "41"]]))

    async def __call__(self, params):
        self.asked.append(params)
        await asyncio.sleep(0)
        if self.fail:
            raise self.fail
        return self.water if "water" in params["query"] else self.air


def make(prom, now=lambda: NOW, **kw):
    return History("http://prom:9090", fetch=prom, clock=now, **kw)


def client(hist):
    return TestClient(create_app(PoolService(MockBackend()), history=hist))


def test_series_reach_the_page_by_body():
    # Bug: pool and hot tub swapped or merged; or a NaN, which JSON can't carry, turning the
    # whole answer into a 500.
    with client(make(Prom())) as c:
        r = c.get("/api/history?range=day")
        assert r.status_code == 200
        assert r.json()["series"] == {"pool": [[NOW, 54.0]], "spa": [[NOW, 100.0]], "air": [[NOW, 41.0]]}


def test_week_asks_for_a_week_in_coarser_steps():
    # Bug: 7 days at the 24-hour step is 1000+ points per line for a phone to draw; or the
    # averaging window not following the step, which skips readings between points.
    prom = Prom()
    asyncio.run(make(prom).get("week", "F"))
    for p in prom.asked:
        assert p["end"] - p["start"] == 7 * 86400
        assert p["step"] == 3600
        assert "[3600s]" in p["query"]


def test_selector_and_unit_are_in_every_query():
    # Bug: a test copy's pretend temperatures drawn into the real pool's graph.
    for q in queries('namespace="pool"', "F", 600).values():
        assert '{namespace="pool",unit="F"}' in q
    # Bug: an empty selector or a stray comma leaving a query Prometheus refuses.
    assert '{unit="F"}' in queries("", "F", 600)["air"]
    assert '{job="pool",unit="F"}' in queries(' job="pool", ', "F", 600)["air"]


def test_many_phones_share_one_query():
    # Bug: every open page, or anyone reloading it, sending its own queries to Prometheus.
    prom, t = Prom(), [NOW]
    h = make(prom, now=lambda: t[0])

    async def go():
        await asyncio.gather(*(h.get("day", "F") for _ in range(10)))
        assert len(prom.asked) == 2          # water and air, once
        t[0] += history_mod.CACHE_SECONDS
        await h.get("day", "F")
        assert len(prom.asked) == 4          # and it does refresh
    asyncio.run(go())


def test_failure_is_not_hammered_and_recovers():
    # Bug: each page load retrying a Prometheus that is down (and waiting for its timeout);
    # or a failure remembered for good.
    prom, t = Prom(), [NOW]
    prom.fail = httpx.ConnectError("refused")
    h = make(prom, now=lambda: t[0])

    async def go():
        for _ in range(3):
            with pytest.raises(HistoryUnavailable):
                await h.get("day", "F")
        assert len(prom.asked) == 2
        prom.fail = None
        t[0] += history_mod.RETRY_SECONDS
        assert (await h.get("day", "F"))["series"]["air"]
    asyncio.run(go())


@pytest.mark.parametrize("answer", [
    {"status": "error", "error": "boom"}, {}, [], None,
    {"status": "success", "data": {"resultType": "vector", "result": []}},
])
def test_an_odd_answer_is_a_503_not_a_crash(answer):
    # Bug: PROMETHEUS_URL pointing at something else (Grafana, a login page) giving a 500.
    prom = Prom()
    prom.water = answer
    with client(make(prom)) as c:
        assert c.get("/api/history").status_code == 503


def test_password_in_the_url_stays_out_of_log_and_page(monkeypatch, caplog):
    # Bug: http://user:secret@prometheus/ showing up in an error guests see or in the log.
    def handler(request):
        raise httpx.ConnectError(f"failed: {request.url}", request=request)

    real = httpx.AsyncClient
    monkeypatch.setattr(history_mod.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    with client(History("http://user:s3cret@prom:9090")) as c:
        r = c.get("/api/history")
        assert r.status_code == 503
        assert "prom" not in r.text.lower()
    assert "temperature history failed" in caplog.text
    assert "s3cret" not in caplog.text


def test_only_known_ranges(monkeypatch):
    # Bug: a guest's text reaching the PromQL, or asking Prometheus for a year of data.
    prom = Prom()
    with client(make(prom)) as c:
        assert c.get("/api/history?range=year").status_code == 422
        assert c.get('/api/history?range=day"}').status_code == 422
    assert prom.asked == []


def test_without_prometheus_the_page_has_no_history(monkeypatch):
    # Bug: the graph offered (and always failing) on every setup without a Prometheus.
    monkeypatch.delenv("PROMETHEUS_URL", raising=False)
    with client(None) as c:
        assert c.get("/api/state").json()["history"] is False
        assert c.get("/api/history").status_code == 404
    monkeypatch.setenv("PROMETHEUS_URL", "http://prom:9090/")
    with client(None) as c:
        assert c.get("/api/state").json()["history"] is True


def test_a_url_without_http_turns_it_off_and_says_so(caplog):
    # Bug: "prometheus:9090" (easy to type) failing on every request with nothing to go on.
    assert History("prometheus:9090").enabled is False
    assert "must start with http" in caplog.text


def test_settings_saved_before_it_existed_show_it():
    # Bug: an owner's saved settings refusing to load, or hiding the graph, after the update.
    from app.config_store import MainPage

    assert MainPage.model_validate({"weather": False}).history is True
