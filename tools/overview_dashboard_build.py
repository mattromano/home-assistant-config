# Generates dashboards/overview.json (the **Home** dashboard, /home-glance, set as the default dashboard so it opens
# instead of HA's built-in Overview) and prints the websocket commands that create it, save it and read it back. Everything at a glance, one section per system; each section heading opens that
# system's own dashboard.
# Usage: python -I tools/overview_dashboard_build.py <repo dir>  > commands.json
# Undo: Settings > Dashboards > Overview > Set as default (the Home dashboard itself can stay or be deleted).
# Colours: Okabe-Ito colour-blind-safe set (blue = good / online / on, orange = needs attention). Never red vs green.
# The repo is public: every eero entity gets an explicit name (their friendly names include the Wi-Fi name).
import json, sys

BLUE, ORANGE = "blue", "orange"


def tile(entity, name=None, icon=None, **extra):
    t = {"type": "tile", "entity": entity}
    if name: t["name"] = name
    if icon: t["icon"] = icon
    t.update(extra)
    return t


def heading(text, icon, path=None, badges=()):
    h = {"type": "heading", "heading": text, "icon": icon}
    if path:
        h["tap_action"] = {"action": "navigate", "navigation_path": path}
    if badges:
        h["badges"] = [dict({"type": "entity", "show_state": True, "show_icon": True}, **b) for b in badges]
    return h


def badge(entity, name=None, icon=None, **extra):
    b = {"type": "entity", "entity": entity, "show_name": bool(name), "show_state": True, "show_icon": True}
    if name: b["name"] = name
    if icon: b["icon"] = icon
    b.update(extra)
    return b


def half(card):
    card["grid_options"] = {"columns": 6}
    return card


def full(card):
    card["grid_options"] = {"columns": "full"}
    return card


def when_available(entity):
    return [{"condition": "state", "entity": entity, "state_not": "unavailable"}]


def go(text, icon, path):
    """A full-width button that opens a system's own dashboard."""
    return full({"type": "button", "name": text, "icon": icon, "show_state": False, "icon_height": "24px",
                 "tap_action": {"action": "navigate", "navigation_path": path}, "layout_options": {"grid_rows": 1}})


ROOMS = [("Bedroom", "light.bedroom_bedroom", "select.bedroom_bedroom_scene"),
         ("Office", "light.office_office", "select.office_office_scene"),
         ("Living room", "light.living_room_living_room", "select.living_room_living_room_scene")]

# ---- Top strip ----
badges = [
    badge("person.matt", icon="mdi:account"),
    badge("weather.home", "Outside"),
    badge("sensor.office_temperature", "Office"),
    badge("sensor.bedroom_temperature", "Bedroom", visibility=when_available("sensor.bedroom_temperature")),
    badge("sensor.home_network_status", "Internet", "mdi:web", color=BLUE),
    badge("sensor.home_network_connected_clients", "Online", "mdi:devices"),
    badge("sensor.rain_el_segundo_24h", "Rain 24h", "mdi:weather-pouring"),
    badge("sensor.lax_movements_today", "LAX today", "mdi:airplane"),
    badge("sensor.f1_next_race", "Next F1", "mdi:flag-checkered"),
    badge("sensor.sun_next_setting", "Sunset", "mdi:weather-sunset-down",
          visibility=[{"condition": "state", "entity": "sun.sun", "state": "above_horizon"}]),
    badge("sensor.sun_next_rising", "Sunrise", "mdi:weather-sunset-up",
          visibility=[{"condition": "state", "entity": "sun.sun", "state": "below_horizon"}]),
]

# ---- Home: weather and rooms ----
home = {"type": "grid", "cards": [
    heading("Home", "mdi:home-thermometer", "/room-temps"),
    full({"type": "weather-forecast", "entity": "weather.home", "forecast_type": "daily", "show_forecast": True}),
    half(tile("sensor.office_temperature", "Office", "mdi:desk")),
    half(tile("sensor.office_humidity", "Office humidity", "mdi:water-percent")),
    # These hide while their sensor is missing: Bedroom has none, and pressure needs the Sense HAT.
    half(tile("sensor.office_pressure", "Office pressure", "mdi:gauge",
              visibility=when_available("sensor.office_pressure"))),
    half(tile("sensor.bedroom_temperature", "Bedroom", "mdi:bed",
              visibility=when_available("sensor.bedroom_temperature"))),
    half(tile("sensor.bedroom_humidity", "Bedroom humidity", "mdi:water-percent",
              visibility=when_available("sensor.bedroom_humidity"))),
    full({"type": "history-graph", "title": "Office, last 24 hours", "hours_to_show": 24,
          "entities": [{"entity": "sensor.office_temperature", "name": "Office"}]}),
]}

# ---- Nearby weather (public Ambient Weather Network stations, packages/nearby_weather.yaml) ----
def station_tiles(prefix):
    return [half(tile(prefix + k, n, i)) for k, n, i in [
        ("temperature", "Temperature", "mdi:thermometer"), ("humidity", "Humidity", "mdi:water-percent"),
        ("wind_speed", "Wind", "mdi:weather-windy"), ("wind_gust", "Gust", "mdi:weather-windy-variant"),
        ("daily_rain", "Rain today", "mdi:weather-rainy"), ("uv_index", "UV index", "mdi:sun-wireless")]]


def stale_tile(entity, name):
    return full(tile(entity, name, "mdi:cloud-alert", color=ORANGE,
                     visibility=[{"condition": "state", "entity": entity, "state": "on"}]))


weather = {"type": "grid", "cards": [
    heading("Nearby weather", "mdi:weather-partly-cloudy", "/local-weather"),
    stale_tile("binary_sensor.es_north_weather_stale", "ES North data is stale"),
    *station_tiles("sensor.outside_es_north_pws_"),
    half(tile("sensor.outside_es_north_pws_relative_pressure", "Pressure", "mdi:gauge")),
    half(tile("sensor.es_north_last_report", "ES North report", "mdi:clock-check-outline")),
    {"type": "heading", "heading": "Penguin Crossing", "heading_style": "subtitle"},
    stale_tile("binary_sensor.penguin_crossing_weather_stale", "Penguin Crossing data is stale"),
    *station_tiles("sensor.penguin_crossing_"),
]}

# ---- Lights ----
lights = {"type": "grid", "cards": [heading("Lights", "mdi:lightbulb-group")]}
for room, light, scene in ROOMS:
    lights["cards"].append(full(tile(light, room, color="amber",
                                     features=[{"type": "light-brightness"}], features_position="inline")))
    lights["cards"].append(full(tile(scene, f"{room} scene", "mdi:palette", hide_state=True,
                                     features=[{"type": "select-options"}], features_position="inline")))
lights["cards"].append(full(tile("media_player.living_room_tv", "Living room TV", "mdi:television",
                                 features=[{"type": "media-player-volume-slider"}], features_position="inline")))

# ---- Rain and lightning ----
lightning_seen = lambda s: [{"condition": "numeric_state", "entity": s, "above": 0}]
rain = {"type": "grid", "cards": [
    heading("Rain", "mdi:weather-pouring", "/rain-el-segundo"),
    half(tile("sensor.rain_el_segundo_season", "El Segundo season", "mdi:water")),
    half(tile("sensor.rain_el_segundo_24h", "El Segundo 24h", "mdi:weather-rainy")),
    half(tile("sensor.rain_stevenson_ranch_season", "Stevenson Ranch season", "mdi:water")),
    half(tile("sensor.rain_stevenson_ranch_percent_of_normal", "Stevenson % of normal", "mdi:percent")),
    half(tile("sensor.rain_el_segundo_rate_15m", "Raining now", "mdi:weather-pouring", color=BLUE,
              visibility=[{"condition": "numeric_state", "entity": "sensor.rain_el_segundo_rate_15m", "above": 0}])),
    half(tile("sensor.el_segundo_yard_lightning_counter", "Lightning (El Segundo)", "mdi:flash", color=ORANGE,
              visibility=lightning_seen("sensor.el_segundo_yard_lightning_counter"))),
    half(tile("sensor.el_segundo_yard_lightning_distance", "Nearest strike", "mdi:map-marker-distance", color=ORANGE,
              visibility=lightning_seen("sensor.el_segundo_yard_lightning_counter"))),
    half(tile("sensor.stevenson_ranch_lightning_counter", "Lightning (Stevenson)", "mdi:flash", color=ORANGE,
              visibility=lightning_seen("sensor.stevenson_ranch_lightning_counter"))),
    go("Open rain report", "mdi:chart-bar", "/rain-el-segundo/report"),
]}

# ---- Network ----
NET = lambda k: "sensor.home_network_" + k
network = {"type": "grid", "cards": [
    heading("Network", "mdi:router-network", "/home-network"),
    half(tile(NET("status"), "Internet", "mdi:web", color=BLUE)),
    half(tile(NET("connected_clients"), "Devices online", "mdi:devices")),
    half(tile(NET("download_speed"), "Download", "mdi:download")),
    half(tile(NET("upload_speed"), "Upload", "mdi:upload")),
    half(tile("sensor.eero_office_status", "Office eero", "mdi:router-wireless")),
    half(tile("sensor.eero_family_room_status", "Family Room eero", "mdi:router-wireless")),
    half(tile("sensor.home_network_data_this_week", "Data this week", "mdi:chart-donut")),
    half(tile(NET("connected_guest_clients"), "Guests", "mdi:account-multiple-outline")),
]}

# ---- Devices: are the things we built still online? ----
DEVICES = [("4gigpi_wireless", "Office Pi", "mdi:raspberry-pi"),
           ("8gigapi_wireless", "Bedroom Pi (HA)", "mdi:raspberry-pi"),
           ("amazon_04cc23ce8_wireless", "Echo Show 5", "mdi:tablet"),
           ("linux_wireless", "Echo Show 8", "mdi:tablet"),
           ("hue_bridge_wired", "Hue Bridge", "mdi:bridge"),
           ("mattpc2_wired", "PC", "mdi:desktop-tower")]
devices = {"type": "grid", "cards": [heading("Devices", "mdi:devices", "/home-network")] + [
    half(tile(f"binary_sensor.{b}_connected", n, i, color=BLUE)) for b, n, i in DEVICES] + [
    half(tile("switch.echo_show_5_camera_armed", "Echo cam armed", "mdi:cctv", color=ORANGE,
              visibility=when_available("switch.echo_show_5_camera_armed"))),
    half(tile("update.eero_office_firmware", "Office eero update", "mdi:update", color=ORANGE,
              visibility=[{"condition": "state", "entity": "update.eero_office_firmware", "state": "on"}])),
    half(tile("update.eero_family_room_firmware", "Family Room eero update", "mdi:update", color=ORANGE,
              visibility=[{"condition": "state", "entity": "update.eero_family_room_firmware", "state": "on"}])),
]}

# ---- LAX ----
lax = {"type": "grid", "cards": [
    heading("LAX runways", "mdi:airplane", "/lax-runways"),
    half(tile("sensor.lax_flow", "Flow", "mdi:windsock")),
    half(tile("sensor.lax_movements_today", "Movements today", "mdi:airplane")),
    half(tile("sensor.lax_go_arounds_today", "Go-arounds today", "mdi:airplane-alert")),
    half(tile("sensor.lax_aircraft_tracked", "Aircraft nearby", "mdi:radar")),
    full(tile("sensor.lax_last_movement", "Latest", "mdi:airplane-takeoff")),
]}

# ---- F1 ----
SESSION = "sensor.f1_session_status"
f1 = {"type": "grid", "cards": [
    heading("Formula 1", "mdi:flag-checkered", "/f1-live"),
    half(tile("sensor.f1_next_race", "Next race", "mdi:calendar-clock")),
    half(tile("sensor.f1_last_race_results", "Last winner", "mdi:trophy")),
    half(tile("binary_sensor.f1_race_week", "Race week", "mdi:calendar-star", color=BLUE)),
    half(tile("weather.f1_weather", "Track weather")),
    half(tile(SESSION, "Session", "mdi:timer-outline", visibility=when_available(SESSION))),
    half(tile("sensor.f1_track_status", "Track", "mdi:flag", visibility=when_available(SESSION))),
    half(tile("sensor.f1_top_three_p1", "P1", "mdi:podium-gold", visibility=when_available(SESSION))),
    half(tile("sensor.f1_session_time_remaining", "Time left", "mdi:timer-sand", visibility=when_available(SESSION))),
]}

# The main view is the home-views page (home-views/index.html, served from www/home/) in one full-height frame.
# Bump PAGE_VERSION after editing it: HA's /local caches files for 31 days.
PAGE_VERSION = 9
page = {"title": "Home", "path": "home", "icon": "mdi:home", "type": "panel",
        "cards": [{"type": "iframe", "url": f"/local/home/index.html?v={PAGE_VERSION}"}]}

cfg = {"title": "Home", "views": [page, {
    "title": "Tiles", "path": "tiles", "icon": "mdi:view-grid", "type": "sections", "max_columns": 4,
    "badges": badges,
    "sections": [home, weather, lights, rain, network, devices, lax, f1]}]}

json.dump(cfg, open(sys.argv[1] + "/dashboards/overview.json", "w", newline="\n"), indent=2)
print(json.dumps([
    {"type": "lovelace/dashboards/create", "url_path": "home-glance", "title": "Home", "icon": "mdi:home",
     "show_in_sidebar": True, "require_admin": False, "mode": "storage"},
    {"type": "lovelace/config/save", "url_path": "home-glance", "config": cfg},
    {"type": "lovelace/config", "url_path": "home-glance"}]))
