"""Tests for the alert triggers and the live rate (heavy.py, radar.py). Run: python3 -m pytest rain-views"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import heavy, radar

HOME = (34.0, -118.0)


def test_trigger_fires_on_every_new_burst_but_not_every_reading():
    t = heavy.Trigger(1.0, 0.5, 600)
    vals = [0.2, 1.2, 1.3, 0.9, 1.1, 0.1, 0.1, 0.1, 1.5]
    assert [t.update(v, i * 360) for i, v in enumerate(vals)] == [False, True, False, False, False, False, False, False, True]


def test_trigger_survives_a_missing_reading():
    t = heavy.Trigger(1.0, 0.5, 600)
    assert t.update(1.2, 0) and not t.update(None, 360) and not t.update(1.2, 720)


class FakeHeavy:
    last_heavy = 0


def moving_cell(s, rate):
    """A cell coming up from the south at 1 row (1.1 km) every 120 s."""
    f = np.zeros((2 * radar.C + 1,) * 2, "f4"); y = radar.C + 8 - (s - 7200) // 120
    rng = np.random.default_rng(3); tex = rng.random((40, 60)).astype("f4")
    f[y - 2:y + 38, radar.C - 30:radar.C + 30] = tex * 2 * rate
    return f


def scan(r, s, rate):
    for q in range(s - 6 * radar.STEP, s + 1, radar.STEP): r.frames.setdefault(q, moving_cell(q, rate))
    return r.judge(s, s + 150)


def test_radar_warns_even_when_the_gauge_alert_just_fired():
    h = FakeHeavy(); h.last_heavy = 7200
    a = scan(radar.Radar(HOME, h, lambda: True, print), 7200, 0.5)
    assert a and a["level"] == "possible" and a["from"] == "S"


def test_radar_reports_what_is_coming_without_an_alert():
    r = radar.Radar(HOME, FakeHeavy(), lambda: True, print)
    assert scan(r, 7200, 0.05) is None
    assert r.latest["from"] == "S" and r.latest["rate"] is not None


def test_same_cell_warns_once():
    r = radar.Radar(HOME, FakeHeavy(), lambda: True, print)
    assert scan(r, 7200, 0.4) and scan(r, 7320, 0.4) is None


def test_cell_that_strengthens_warns_again_as_likely():
    r = radar.Radar(HOME, FakeHeavy(), lambda: True, print)
    assert scan(r, 7200, 0.4)["level"] == "possible" and scan(r, 7320, 0.6)["level"] == "likely"


def make(tmp_path, near=()):
    cfg = {"home": HOME, "near": list(near), "webhook": "x"}
    main = {"name": "East (Ambient)", "mac": "m", "counter": "c"}
    return heavy.HeavyRain(main, cfg, str(tmp_path / "h.json"), None, lambda p, t: None, lambda *a: None)


def test_gauge_alert_fires_for_each_burst(tmp_path):
    h = make(tmp_path); h.record = lambda a: None; total, t = 0.0, 1_000_000
    for per_min in [0.02] * 10 + [0] * 40 + [0.02] * 10:
        total += per_min; t += 60; h.gauges["main"].add(t, total); h.judge(h.gauges["main"])
    assert [b["kind"] for _, b in h.outbox] == ["now", "now"]


def test_live_rate_is_the_middle_reading_and_says_what_is_coming(tmp_path):
    h = make(tmp_path, [{"mac": m, "name": m, "counter": "c"} for m in "st"])
    for k in range(6):
        h.gauges["main"].add(1_000_000 + 60 * k, .02 * k); h.near["s"].add(1_000_000 + 60 * k, .004 * k); h.near["t"].add(1_000_000 + 60 * k, .006 * k)
    now = 1_000_330
    h.radar = type("R", (), {"latest": {"scan": now - 200, "rate": .2, "eta": 10, "from": "S", "mph": 35, "level": "possible"}})()
    live = h.live(now)
    assert live["station_rate"] == 1.2 and live["rate"] == 0.36 and live["soon"]["eta"] == 10 and live["soon"]["level"] == "possible"
    h.radar.latest["scan"] = now - 3600                           # an old scan says nothing about now
    assert h.live(now)["soon"] is None


def test_silent_neighbour_is_left_out(tmp_path):
    h = make(tmp_path, [{"mac": "s", "name": "South", "counter": "c"}])
    for k in range(6): h.gauges["main"].add(1_000_000 + 60 * k, .02 * k)
    h.near["s"].add(990_000, 0)
    assert h.live(1_000_330)["rate"] == 1.2


def test_coming_clears_as_soon_as_the_cell_is_past():
    r = radar.Radar(HOME, FakeHeavy(), lambda: True, print)
    scan(r, 7200, 0.4); assert r.latest["level"] == "possible"
    for q in list(r.frames): r.frames[q] = r.frames[q] * 0.01
    r.judge(7200, 7400)
    assert r.latest["level"] is None
