# Generates dashboards/rain-el-segundo.json (the Rain dashboard, /rain-el-segundo) and prints the websocket
# commands that save it: lovelace/config/save, then lovelace/config to read it back.
# Usage: python -I tools/rain_dashboard_build.py <repo dir>  > commands.json
import json, sys

E = lambda k: "sensor.rain_el_segundo_" + k
RANGE, MODE, GRAIN = "input_select.rain_range", "input_select.rain_cumulative_mode", "input_select.rain_grain"
FULL = {"grid_options": {"columns": "full"}}
# (helper option, button label, title text, default period, days_to_show, grains this range offers)
# statistics-graph starts its chart at now - (24 * days_to_show + 1) hours, hence the odd days_to_show values.
# 5-minute statistics only exist for the last ~10 days (and only since HA's own recording began).
RANGES = [("1 hour",   "1h",  "1h",      "5minute", 0.001,     ["5 min"]),
          ("12 hours", "12h", "12h",     "hour",    0.45834,   ["5 min", "Hourly"]),
          ("24 hours", "24h", "24h",     "hour",    0.958334,  ["5 min", "Hourly"]),
          ("3 days",   "3d",  "3 days",  "hour",    2.958334,  ["5 min", "Hourly", "Daily"]),
          ("7 days",   "7d",  "7 days",  "hour",    6.958334,  ["Hourly", "Daily"]),
          ("30 days",  "30d", "30 days", "day",     29.958334, ["Hourly", "Daily"]),
          ("90 days",  "90d", "90 days", "day",     89.958334, ["Hourly", "Daily"])]
MODES = [("From chart start", "From chart start", "sum"), ("Season total", "Season total", "state")]
GRAINS = {"5 min": "5minute", "Hourly": "hour", "Daily": "day"}
PERIOD_NAME = {"5minute": "5-min", "hour": "hourly", "day": "daily"}

def button(sel, opt, label, active, extra=None):
    return {"type": "conditional",
            "conditions": [{"condition": "state", "entity": sel, ("state" if active else "state_not"): opt}] + (extra or []),
            "card": {"type": "button", "name": label, "show_state": False, "icon_height": "24px",
                     "icon": "mdi:radiobox-marked" if active else "mdi:radiobox-blank",
                     "tap_action": {"action": "perform-action", "perform_action": "input_select.select_option",
                                    "target": {"entity_id": sel}, "data": {"option": opt}}}}

def row(sel, opts):
    return {"type": "horizontal-stack", **FULL,
            "cards": [b for opt, label, *_ in opts for b in (button(sel, opt, label, True), button(sel, opt, label, False))]}

def grain_rows():
    # One grain row per range (shown only for that range), holding Auto plus the grains that range offers.
    # Only single-value conditions, so it works on every HA version.
    rows = []
    for opt, _, _, _, _, grains in RANGES:
        cards = [b for g in ["Auto"] + grains for b in (button(GRAIN, g, g, True), button(GRAIN, g, g, False))]
        rows.append({"type": "conditional", **FULL, "conditions": [{"condition": "state", "entity": RANGE, "state": opt}],
                     "card": {"type": "horizontal-stack", "cards": cards}})
    return rows

def charts(title, period, days):
    cards = []
    for mopt, _, stat in MODES:
        cards.append({"type": "conditional", "conditions": [{"condition": "state", "entity": MODE, "state": mopt}],
                      "card": {"type": "statistics-graph", "chart_type": "line", "period": period, "days_to_show": days,
                               "title": f"Cumulative rain, last {title}" + (" (season total, resets Oct 1)" if stat == "state" else "")
                                        + f" · {PERIOD_NAME[period]}",
                               "stat_types": [stat], "hide_legend": True,
                               "entities": [{"entity": E("season"), "name": "Rain"}]}})
    rate_title = {"5minute": "15m rain rate, last {} (5-min avg)", "hour": "15m rain rate, last {} (hourly avg)",
                  "day": "Peak 15m rain rate per day, last {}"}[period].format(title)
    cards.append({"type": "statistics-graph", "chart_type": "bar", "period": period, "days_to_show": days,
                  "title": rate_title, "stat_types": ["max" if period == "day" else "mean"], "hide_legend": True,
                  "entities": [{"entity": E("rate_15m"), "name": "15m rate"}]})
    return {"type": "vertical-stack", "cards": cards}

def range_cards(opt, label, title, period, days, grains):
    # Auto (or a grain this range doesn't offer) uses the range's default period: "not any of this range's grains".
    on_range = {"condition": "state", "entity": RANGE, "state": opt}
    auto = [on_range] + [{"condition": "state", "entity": GRAIN, "state_not": g} for g in grains]
    cards = [{"type": "conditional", **FULL, "conditions": auto, "card": charts(title, period, days)}]
    cards += [{"type": "conditional", **FULL, "conditions": [on_range, {"condition": "state", "entity": GRAIN, "state": g}],
               "card": charts(title, GRAINS[g], days)} for g in grains]
    return cards

now = {"type": "grid", "cards": [
    {"type": "heading", "heading": "El Segundo Yard (LA County 2531000)", "icon": "mdi:weather-pouring"},
    {"type": "entities", **FULL,
     "entities": [{"entity": E(w), "name": w.capitalize() if w == "season" else w}
                  for w in ["15m", "30m", "1h", "2h", "3h", "6h", "12h", "24h", "season"]]
                 + [{"type": "divider"}, {"entity": E("rate_15m"), "name": "Rate (15m)"},
                    {"entity": E("rate_30m"), "name": "Rate (30m)"},
                    # Blitzortung (custom integration, 25 mi around the gauge): strikes in the last 120 min
                    {"type": "divider"}, {"entity": "sensor.el_segundo_yard_lightning_counter", "name": "Lightning (25 mi, 2 h)"},
                    {"entity": "sensor.el_segundo_yard_lightning_distance", "name": "Nearest strike"},
                    {"entity": "sensor.el_segundo_yard_lightning_azimuth", "name": "Direction"}]},
    {"type": "statistics-graph", **FULL, "title": "Rain per day, last 7 days", "chart_type": "bar", "period": "day",
     "days_to_show": 7, "stat_types": ["change"], "hide_legend": True,
     "entities": [{"entity": E("season"), "name": "Rain"}]}]}
hist = {"type": "grid", "column_span": 2,
        "cards": [{"type": "heading", "heading": "History", "icon": "mdi:chart-line"},
                  row(RANGE, RANGES), row(MODE, MODES)] + grain_rows() + [c for r in RANGES for c in range_cards(*r)]}
# Full rain report from the rain-views service (rain-views/), on its own full-height "Report" tab.
# The page lives in www/rain and HA caches /local files for 31 days, so bump PAGE_VERSION whenever
# index.html changes. skin=ha matches HA's own background and card colors.
PAGE_VERSION = 7
REPORT = f"/local/rain/index.html?v={PAGE_VERSION}&skin=ha"
now["cards"].append({"type": "button", "name": "Open rain report", "icon": "mdi:chart-box-outline",
                     "show_state": False, "tap_action": {"action": "navigate", "navigation_path": "/rain-el-segundo/report"},
                     "grid_options": {"columns": "full", "rows": 1}})
report = {"title": "Report", "path": "report", "type": "panel", "icon": "mdi:chart-box-outline",
          "cards": [{"type": "iframe", "url": REPORT}]}
cfg = {"title": "Rain", "views": [{"title": "El Segundo rain", "path": "el-segundo", "type": "sections",
                                   "max_columns": 3, "sections": [now, hist]}, report]}
json.dump(cfg, open(sys.argv[1] + "/dashboards/rain-el-segundo.json", "w", newline="\n"), indent=2)
print(json.dumps([{"type": "lovelace/config/save", "url_path": "rain-el-segundo", "config": cfg},
                  {"type": "lovelace/config", "url_path": "rain-el-segundo"}]))
