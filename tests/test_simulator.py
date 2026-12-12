"""Settings > Simulator: the mock pool's cover and air temperature. Each test names the
bug it would catch."""

import pytest
from fastapi.testclient import TestClient

from app.backends.mock import MockBackend
from app.main import create_app
from app.owner_auth import OwnerGate
from app.service import PoolService

PIN = "48151623"


class RealishBackend:
    """MockBackend without the simulator, like the iaqualink backend."""

    def __init__(self):
        self._b = MockBackend()

    def __getattr__(self, name):
        if name in ("simulate", "simulator"):
            raise AttributeError(name)
        return getattr(self._b, name)


def make(backend):
    svc = PoolService(backend, poll_seconds=3600, settle_seconds=0)
    return TestClient(create_app(svc, OwnerGate(PIN, b"x" * 32)))


@pytest.fixture
def client():
    with make(MockBackend()) as c:
        assert c.post("/api/advanced/unlock", json={"pin": PIN}).status_code == 200
        yield c


def sim(client, **body):
    return client.post("/api/simulator", json=body)


@pytest.mark.parametrize("cover,blocked", [("open", None), ("partially_open", "partially_open"), ("closed", "closed")])
def test_cover_drives_the_lock(client, cover, blocked):
    # Bug: the simulated position only changes the Simulator's own display, or maps to
    # the wrong panel code, so the cover lock can't be tried.
    assert sim(client, cover="open" if cover != "open" else "closed").status_code == 200
    s = sim(client, cover=cover).json()
    assert s["simulator"]["cover"] == s["pool"]["cover"] == cover
    spill = next(t for t in s["toggles"] if t["id"] == "spillover")
    assert spill["cover_blocked"] == blocked


def test_air_temp_drives_maintain(client):
    # Bug: the simulated air doesn't reach the 60 degree Maintain rule.
    s = sim(client, air_temp=59).json()
    assert (s["air_temp"], s["temp_control"]["maintain_blocked"]) == (59, "air")
    s = sim(client, air_temp=60).json()
    assert (s["air_temp"], s["temp_control"]["maintain_blocked"]) == (60, None)


def test_changing_one_keeps_the_other(client):
    # Bug: an omitted field is written as None, so moving the cover wipes the air reading.
    sim(client, air_temp=45)
    assert sim(client, cover="open").json()["simulator"] == {"cover": "open", "air_temp": 45}


@pytest.mark.parametrize("body", [{"cover": "ajar"}, {"air_temp": 121}, {"air_temp": "70"}, {"air": 70}])
def test_bad_values_are_refused(client, body):
    # Bug: an unknown cover raises a KeyError (500), or a typo'd field is silently ignored.
    assert client.post("/api/simulator", json=body).status_code == 422


def test_needs_the_owner_pin():
    # Bug: any guest on the page can move the simulated cover (the route skips the gate).
    with make(MockBackend()) as c:
        assert sim(c, cover="open").status_code == 401
        assert c.get("/api/state").json()["simulator"]["cover"] == "closed"


def test_absent_on_a_real_pool():
    # Bug: production shows the Simulator, or accepts writes to it.
    with make(RealishBackend()) as c:
        c.post("/api/advanced/unlock", json={"pin": PIN})
        assert "simulator" not in c.get("/api/state").json()
        assert sim(c, cover="open").status_code == 404


def test_the_iaqualink_backend_has_no_simulator():
    # Bug: someone adds simulate() to the shared or real backend, turning it on in production.
    from app.backends.iaqualink import IAqualinkBackend

    assert not hasattr(IAqualinkBackend, "simulate")
