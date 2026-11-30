from lxml import etree as ET
import app

XML = b'''<tv><channel id="4008"><display-name>Orlando Magic</display-name><icon src="https://example.test/OrlandoMagic.nba.png"/></channel><channel id="4009"><display-name>Detroit Pistons</display-name><icon src="https://example.test/DetroitPistons.nba.png"/></channel><programme start="20261129230000 +0000" stop="20261130023000 +0000" channel="4008"><title>Orlando Magic @ Detroit Pistons  &#7488;&#7506;&#7510;&#7497;</title><desc>NBA action live</desc></programme><programme channel="4008"><title>No Game Today</title></programme></tv>'''


def test_only_programme_title_and_icon_change():
    def fake_artwork(league, away, home):
        return "test.jpg"
    def fake_generic(league):
        assert league == "basketball/nba"
        return "league-nba.jpg"
    result, stats = app.transform(XML, painter=fake_artwork, lookup=lambda *_: None, generic_painter=fake_generic)
    before, after = ET.fromstring(XML), ET.fromstring(result)
    assert ET.tostring(before.find("channel")) == ET.tostring(after.find("channel"))
    assert after.find("programme/title").text == "Orlando Magic v. Detroit Pistons"
    assert after.find("programme/desc").text == "NBA action live"
    assert after.find("programme/icon").get("src").endswith("/artwork/test.jpg")
    inactive = after.findall("programme")[1]
    assert inactive.findtext("title") == "No Game Today"
    assert inactive.find("icon").get("src").endswith("/artwork/league-nba.jpg")
    assert inactive.find("icon").get("width") == "600"
    assert inactive.find("icon").get("height") == "900"
    assert stats["enriched"] == 1


def test_unmatched_remains_unchanged():
    xml = b'<tv><programme><title>Weather Forecast</title><desc>Clear skies</desc></programme></tv>'
    result, stats = app.transform(xml, lookup=lambda *_: None)
    assert ET.fromstring(result).find("programme/title").text == "Weather Forecast"
    assert ET.fromstring(result).find("programme/icon") is None
    assert stats["enriched"] == 0


def test_matchup_detection():
    assert app.parse_matchup("Orlando Magic @ Detroit Pistons", "") == ("Orlando Magic", "Detroit Pistons")
    assert app.parse_matchup("NBA Basketball", "Orlando Magic at Detroit Pistons") == ("Orlando Magic", "Detroit Pistons")


def test_requests_only_serve_last_build(monkeypatch, tmp_path):
    monkeypatch.setattr(app, "DATA", tmp_path)
    monkeypatch.setattr(app, "SOURCE_URL", "https://example.test/epg")
    monkeypatch.setattr(app, "state", {})
    calls = []
    def fetch(url):
        calls.append(url)
        return b"<tv/>"
    monkeypatch.setattr(app, "fetch", fetch)
    client = app.app.test_client()
    assert client.get("/xmltv.xml").status_code == 503
    assert calls == []
    app.refresh()
    first = client.get("/xmltv.xml")
    assert first.status_code == 200
    assert client.get("/xmltv.xml").data == first.data
    client.get("/health")
    client.get("/api/status")
    client.get("/artwork/missing.jpg")
    assert len(calls) == 1
    def fail(url):
        raise RuntimeError("offline")
    monkeypatch.setattr(app, "fetch", fail)
    app.refresh()
    assert client.get("/xmltv.xml").data == first.data
    assert app.state["refreshing"] is False


def test_refresh_interval(monkeypatch):
    import pytest
    monkeypatch.delenv("REFRESH_INTERVAL", raising=False)
    assert app.refresh_interval_seconds() == 21600
    monkeypatch.setenv("REFRESH_INTERVAL", "120")
    assert app.refresh_interval_seconds() == 7200
    for invalid in ("0", "-1", "abc"):
        monkeypatch.setenv("REFRESH_INTERVAL", invalid)
        with pytest.raises(ValueError):
            app.refresh_interval_seconds()


def test_refresh_loop(monkeypatch):
    import pytest
    calls = []
    monkeypatch.setattr(app, "REFRESH_INTERVAL", 7200)
    monkeypatch.setattr(app, "refresh", lambda: calls.append("refresh"))
    monkeypatch.setattr(app.time, "monotonic", lambda: 100)
    def sleep(seconds):
        assert seconds == 7200
        raise StopIteration
    monkeypatch.setattr(app.time, "sleep", sleep)
    with pytest.raises(StopIteration):
        app.refresh_loop()
    assert calls == ["refresh"]
