# Generates dashboards/home-network.json (the Network dashboard, /home-network) and prints the websocket
# commands that set it up: register the ApexCharts and network-usage cards, create the dashboard if missing,
# save its config.
# Usage: python -I tools/network_dashboard_build.py <repo dir>  > commands.json
# Data comes from the eero integration. Colours are the Okabe-Ito colour-blind-safe set: blue = good / online,
# orange = weak / offline. Never use red vs green alone here.
import json, sys

APEX_URL = "/local/apexcharts-card/apexcharts-card.js?v=2.2.3"
# network-views/network-usage-card.js, copied to www/network/ by network-views/install.sh. Bump after editing it.
USAGE_CARD_URL = "/local/network/network-usage-card.js?v=1"
BLUE, ORANGE, SKY, YELLOW, GREY = "#0072B2", "#E69F00", "#56B4E9", "#F0E442", "#999999"

NET = lambda k: "sensor.home_network_" + k
EERO = {"Office": "eero_office", "Family Room": "eero_family_room"}

# eero client entities are named after the hostname each device first reported, not the eero nickname.
# (entity base without domain/suffix, display name, wireless?)
KEY = [("amazon_04cc23ce8_wireless", "Echo Show 5", True),
       ("linux_wireless", "Echo Show 8", True),
       ("4gigpi_wireless", "Office Pi", True),
       ("8gigapi_wireless", "Bedroom Pi", True),
       ("hue_bridge_wired", "Hue Bridge", False),
       ("mattpc2_wired", "PC", False)]
SIGNAL_COLOURS = [BLUE, ORANGE, SKY, YELLOW]
# Friendlier names for the full device table (keyed by the entity base: hostname + connection type).
# Entity ids were renamed on 2026-12-01 to drop the Wi-Fi network name the eero integration puts in them.
NICK = {b: n for b, n, _ in KEY} | {
    "android_3c66ec45a87f4773954fa734d6b7147a_wireless": "Chromecast",
    "lgwebostv_wireless": "LG TV", "matts_macbook_pro_wireless": "MacBook Pro", "iphone_wireless": "iPhone"}


def tile(entity, name=None, icon=None, **extra):
    t = {"type": "tile", "entity": entity}
    if name: t["name"] = name
    if icon: t["icon"] = icon
    t.update(extra)
    return t


def press(button, name, icon, confirm):
    return tile(button, name, icon, hide_state=True,
                tap_action={"action": "perform-action", "perform_action": "button.press",
                            "target": {"entity_id": button}, "confirmation": {"text": confirm}})


def apex(title, span, series, **extra):
    c = {"type": "custom:apexcharts-card", "graph_span": span,
         "header": {"show": True, "title": title, "show_states": True, "colorize_states": True},
         "series": series, "grid_options": {"columns": "full"}}
    c.update(extra)
    return c


def LABEL(text):
    """Band label drawn as plain text (ApexCharts gives labels a white box by default)."""
    return {"text": text, "position": "left", "textAnchor": "start", "offsetX": 4, "borderWidth": 0,
            "style": {"background": "transparent", "color": GREY, "fontSize": "11px"}}


def heading(text, icon):
    return {"type": "heading", "heading": text, "icon": icon}


# ---- Internet ----
internet = {"type": "grid", "cards": [
    heading("Internet", "mdi:web"),
    tile(NET("status"), "Internet", "mdi:web"),
    tile(NET("public_ip"), "Public IP", "mdi:ip-network"),
    tile(NET("connected_clients"), "Devices online", "mdi:devices"),
    tile(NET("connected_guest_clients"), "Guests", "mdi:account-multiple-outline"),
    {"type": "gauge", "entity": NET("download_speed"), "name": "Download", "min": 0, "max": 10000, "unit": "Mbit/s"},
    {"type": "gauge", "entity": NET("upload_speed"), "name": "Upload", "min": 0, "max": 10000, "unit": "Mbit/s"},
    press("button.home_network_run_speed_test", "Run speed test", "mdi:speedometer",
          "Run an eero speed test now? It uses the connection flat out for about a minute."),
    apex("Speed tests (30 days)", "30d", [
        {"entity": NET("download_speed"), "name": "Download", "color": BLUE, "curve": "stepline", "extend_to": "now"},
        {"entity": NET("upload_speed"), "name": "Upload", "color": ORANGE, "curve": "stepline", "extend_to": "now"}],
        yaxis=[{"min": 0, "decimals": 0}],
        apex_config={"markers": {"size": 3}, "stroke": {"width": 2}}),
]}

# ---- eeros ----
eeros = {"type": "grid", "cards": [heading("eeros", "mdi:router-wireless")]}
for name, base in EERO.items():
    eeros["cards"] += [tile(f"sensor.{base}_status", name, "mdi:router-wireless"),
                       tile(f"sensor.{base}_connected_clients", f"{name} devices", "mdi:devices"),
                       tile(f"update.{base}_firmware", f"{name} firmware")]
eeros["cards"] += [
    apex("Devices per eero (24 h)", "24h", [
        {"entity": f"sensor.{b}_connected_clients", "name": n, "color": c, "type": "area", "curve": "stepline",
         "group_by": {"func": "last", "duration": "10min"}} for (n, b), c in zip(EERO.items(), [BLUE, ORANGE])],
        stacked=True, yaxis=[{"min": 0, "decimals": 0}]),
]

# ---- Data used this week, by device (full width, first) ----
# The eero integration's per-client sensor.<base>_data_usage_week (eero options: activity -> clients ->
# data_usage_week). The card finds them all itself; these are display names for the entity bases.
# (The per-eero data_usage_week sensors only count each eero unit's own traffic, so they're not charted.)
USAGE_NAMES = NICK | {
    "f63a66d8618d_wireless": "Matt's iPhone", "iphone_wireless": "iPhone (2nd)",
    "8gigapi_wireless": "Bedroom Pi (HA)", "homeassistant_wireless": "Old HA Pi 3",
    "android_3c66ec45a87f4773954fa734d6b7147a_wireless": "onn. Google TV", "x02600gwgprv_wireless": "Roku",
    "a4_c1_e8_0d_4d_1c_wireless": "Nintendo", "rpsd7bympk4_wired": "Dell", "yn00te439812_wireless": "YN00TE439812"}
usage = {"type": "grid", "column_span": 3, "cards": [
    {"type": "custom:network-usage-card", "names": USAGE_NAMES, "min_mb": 10, "grid_options": {"columns": "full"}}]}

# ---- Key devices ----
devices = {"type": "grid", "cards": [heading("Key devices", "mdi:lan-connect")]}
for base, name, wifi in KEY:
    devices["cards"].append(tile(f"binary_sensor.{base}_connected", name,
                                 "mdi:wifi" if wifi else "mdi:ethernet",
                                 color="blue", features_position="bottom"))
devices["cards"] += [
    apex("Wi-Fi signal (24 h)", "24h", [
        {"entity": f"sensor.{b}_signal_strength", "name": n, "color": c, "stroke_width": 2,
         "group_by": {"func": "avg", "duration": "10min"}}
        for (b, n, _), c in zip([k for k in KEY if k[2]], SIGNAL_COLOURS)],
        yaxis=[{"min": -90, "max": -30, "decimals": 0}],
        apex_config={"annotations": {"yaxis": [
            {"y": -90, "y2": -70, "fillColor": ORANGE, "opacity": 0.12,
             "label": LABEL("weak")},
            {"y": -70, "y2": -60, "fillColor": YELLOW, "opacity": 0.10,
             "label": LABEL("fair")}]}}),
]

# ---- All devices (markdown table, online first, then strongest signal) ----
TABLE = """{%- set nick = NICK_JSON -%}
{%- set ns = namespace(rows=[]) -%}
{%- for b in expand(integration_entities('eero')) if b.domain == 'binary_sensor' and b.entity_id.endswith('_connected')
      and 'unassigned' not in b.entity_id -%}
  {%- set base = b.entity_id[14:-10] -%}
  {%- set host = base -%}
  {%- set sig = states('sensor.' ~ base ~ '_signal_strength') -%}
  {%- set wired = host.endswith('_wired') -%}
  {%- set s = sig | int(-999) -%}
  {%- set on = b.state == 'on' -%}
  {%- set ns.rows = ns.rows + [{'n': nick.get(host, b.name.split(' (')[0]), 'on': on, 'w': wired, 's': s,
        'ip': states('sensor.' ~ base ~ '_ip_address'),
        'k': (1000 if on else 0) + (0 if wired else (s if s > -999 else -200))}] -%}
{%- endfor -%}
| | Device | Signal | Address |
|:--|:--|--:|:--|
{% for r in ns.rows | sort(attribute='k', reverse=true) -%}
| {{ '🔵' if r.on else '🟠' }} | {{ r.n }}{{ '' if r.on else ' (offline)' }} | {{ 'wired' if r.w else (r.s ~ ' dBm' if r.s > -999 else '–') }} | {{ r.ip if r.ip not in ['unknown', 'unavailable'] else '–' }} |
{% endfor %}"""
table = {"type": "grid", "column_span": 2, "cards": [
    heading("All devices", "mdi:format-list-bulleted"),
    {"type": "markdown", "content": TABLE.replace("NICK_JSON", json.dumps(NICK)), "grid_options": {"columns": "full"}}]}

# ---- Controls ----
controls = {"type": "grid", "cards": [
    heading("Controls", "mdi:tune"),
    tile("switch.home_network_guest_network", "Guest network", "mdi:account-key"),
    {"type": "picture-entity", "entity": "image.home_network_guest_network_qr_code", "name": "Guest Wi-Fi QR",
     "show_state": False, "grid_options": {"columns": 6}},
] + [press(f"button.{b}_reboot", f"Restart {n} eero", "mdi:restart",
           f"Restart the {n} eero? Devices connected to it drop off for a few minutes.")
     for n, b in EERO.items()] + [
    press("button.home_network_reboot", "Restart whole network", "mdi:restart-alert",
          "Restart ALL eeros? The whole house loses internet for several minutes."),
]}

# History tab: the network-views service's page (network-views/), full height. Bump HISTORY_VERSION after
# editing network-views/index.html, since HA's /local serves files with a long cache lifetime.
HISTORY_VERSION = 1
history = {"title": "History", "path": "history", "type": "panel", "icon": "mdi:chart-timeline-variant",
           "cards": [{"type": "iframe", "url": f"/local/network/index.html?v={HISTORY_VERSION}"}]}

# History opens first; the live Network view is the second tab.
cfg = {"title": "Network", "views": [history, {"title": "Network", "path": "overview", "type": "sections", "max_columns": 3,
                                      "sections": [usage, internet, eeros, devices, table, controls]}]}

json.dump(cfg, open(sys.argv[1] + "/dashboards/home-network.json", "w", newline="\n"), indent=2)
print(json.dumps([
    {"type": "lovelace/resources/create", "res_type": "module", "url": APEX_URL},
    {"type": "lovelace/resources/create", "res_type": "module", "url": USAGE_CARD_URL},
    {"type": "lovelace/dashboards/create", "url_path": "home-network", "title": "Network", "icon": "mdi:router-network",
     "show_in_sidebar": True, "require_admin": False, "mode": "storage"},
    {"type": "lovelace/config/save", "url_path": "home-network", "config": cfg},
    {"type": "lovelace/config", "url_path": "home-network"}]))
