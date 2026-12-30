"""The page never pairs with an old script, even behind a proxy that caches for hours."""

import re

from fastapi.testclient import TestClient

from app import main
from app.backends.mock import MockBackend
from app.service import PoolService


def page():
    with TestClient(main.create_app(PoolService(MockBackend()))) as c:
        r = c.get("/")
        assert r.headers["cache-control"] == "no-cache"
        refs = re.findall(r'(?:src|href)="(/static/[^"]+\.(?:js|css)(?:\?[^"]*)?)"', r.text)
        for ref in refs:
            assert c.get(ref).status_code == 200, ref
        return refs


def test_a_changed_script_gets_a_new_address(tmp_path, monkeypatch):
    # Bug: after an update behind Cloudflare, browsers kept the old app.js for 4 hours, so
    # the new page's Temperature history never appeared.
    copy = tmp_path / "static"
    for f in main.STATIC.rglob("*"):
        if f.is_file():
            to = copy / f.relative_to(main.STATIC)
            to.parent.mkdir(parents=True, exist_ok=True)
            to.write_bytes(f.read_bytes())
    monkeypatch.setattr(main, "STATIC", copy)
    before = page()
    assert len(before) > 10 and all("?v=" in ref for ref in before)
    assert page() == before             # a restart alone downloads nothing again
    (copy / "app.js").write_text("// changed")
    changed = set(page()) - set(before)
    assert [ref.split("?")[0] for ref in changed] == ["/static/app.js"]
