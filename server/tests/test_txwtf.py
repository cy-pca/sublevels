"""TX.WTF beside the hub: embedded by default, a separate instance, or off."""

import sys
import types

import pytest

from sublevels import txwtf_service as tx


def test_plans():
    assert tx.plan(None, None).mode == "embedded"
    assert tx.plan(None, None).url == "http://127.0.0.1:8086"
    assert tx.plan("embedded", "0.0.0.0:9000").listen == "0.0.0.0:9000"
    ext = tx.plan("https://tx.example", None)
    assert (ext.mode, ext.url) == ("external", "https://tx.example")
    assert tx.plan("off", None).mode == "off"
    with pytest.raises(ValueError):
        tx.plan("sometimes", None)


@pytest.fixture
def fake_txwtf(monkeypatch):
    """A stand-in txwtf.api with a create_app, so no TX.WTF is needed."""
    pkg, api = types.ModuleType("txwtf"), types.ModuleType("txwtf.api")
    app = object()
    api.create_app = lambda: app
    pkg.api = api
    monkeypatch.setitem(sys.modules, "txwtf", pkg)
    monkeypatch.setitem(sys.modules, "txwtf.api", api)
    return app


def test_embedded_serves_txwtf_on_the_loop(fake_txwtf):
    served = []
    p = tx.start(None, "127.0.0.1:9123", lambda app, host, port: served.append((app, host, port)))
    assert served == [(fake_txwtf, "127.0.0.1", 9123)]
    assert p.as_tree() == {"mode": "embedded", "url": "http://127.0.0.1:9123"}


def test_default_without_txwtf_warns_and_runs_without_it(monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "txwtf", None)  # importing it raises ImportError
    monkeypatch.setitem(sys.modules, "txwtf.api", None)  # even after another test imported it
    served = []
    p = tx.start(None, None, lambda *a, **k: served.append(a))
    assert p.mode == "off" and served == [] and "not installed" in caplog.text


def test_embedded_asked_for_without_txwtf_stops(monkeypatch):
    monkeypatch.setitem(sys.modules, "txwtf", None)
    monkeypatch.setitem(sys.modules, "txwtf.api", None)
    with pytest.raises(SystemExit):
        tx.start("embedded", None, lambda *a, **k: None)


def test_external_and_off_serve_nothing():
    served = []
    assert tx.start("https://tx.example", None, lambda *a, **k: served.append(a)).mode == "external"
    assert tx.start("off", None, lambda *a, **k: served.append(a)).mode == "off"
    assert served == []


def test_web_env_names_the_web_app_installed_beside_txwtf(tmp_path):
    web = tmp_path / "share" / "txwtf-spa" / "web"
    web.mkdir(parents=True)
    (web / "index.html").write_text("<html></html>")
    assert tx.web_env({}, prefix=str(tmp_path)) == {"TXWTF_WEB_DIR": str(web)}


def test_web_env_keeps_a_set_web_dir_and_needs_an_installed_web_app(tmp_path):
    assert tx.web_env({"TXWTF_WEB_DIR": "/elsewhere"}, prefix=str(tmp_path)) == {}
    assert tx.web_env({}, prefix=str(tmp_path)) == {}  # no txwtf-spa in this prefix


def test_geo_env_hands_txwtf_the_hubs_geoip_database():
    """TX.WTF places callers for its users' country rules on calls by the hub's own GeoIP
    database (C4); without it every caller is ZZ to those rules."""
    db = "/var/lib/sublevels/GeoLite2-City.mmdb"
    assert tx.geo_env({"SUBLEVELS_GEOIP_DB": db}) == {"GEOIP_DATABASE_PATH": db}
    assert tx.geo_env({"SUBLEVELS_GEOIP_DB": db, "GEOIP_DATABASE_PATH": "/elsewhere"}) == {}
    assert tx.geo_env({"SUBLEVELS_GEOIP_DB": " "}) == {} and tx.geo_env({}) == {}


def test_web_env_finds_the_web_app_beside_the_txwtf_package(tmp_path, monkeypatch):
    """An embedding interpreter (arisrvx) may report another sys.prefix: the prefix the txwtf
    package is installed in counts too."""
    pkg = tmp_path / "lib" / "python3.12" / "site-packages" / "txwtf"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    web = tmp_path / "share" / "txwtf-spa" / "web"
    web.mkdir(parents=True)
    (web / "index.html").write_text("<html></html>")
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "elsewhere"))
    monkeypatch.syspath_prepend(str(pkg.parent))
    monkeypatch.delitem(sys.modules, "txwtf", raising=False)
    assert tx.web_env({}) == {"TXWTF_WEB_DIR": str(web)}
