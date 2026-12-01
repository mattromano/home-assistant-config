# Home Assistant config

Config for the Home Assistant on the **8gigapi** (Raspberry Pi, `192.168.4.98`), which runs
`ghcr.io/home-assistant/home-assistant:stable` in Docker with `/config` mounted from
`/mnt/usb1/homeassistant/config`. SSH in as `matt`. The files there are owned by root, so edit them with `sudo`.

## What's here
- `configuration.yaml`, `automations.yaml`, `scripts.yaml`, `scenes.yaml`, `blueprints/`
- `packages/`: loaded by `homeassistant: packages: !include_dir_named packages`
  - `la_rain_dashboard.yaml`: `input_select.rain_range` (1 hour / 12 hours / 24 hours / 3 days), and
    `input_select.rain_cumulative_mode` (From chart start / Season total), set by the buttons on the Rain dashboard. Reload with `input_select.reload`, no restart needed.
  - `la_rain_gauge.yaml`: LA County ALERT gauge 2531000 (El Segundo Yard), read from
    the [LA Rain](https://github.com/pachterlab/larain) API. The 15m-24h windows add up the 0.01" bucket tips
    from the county's 48h tip log (`/api/gauge?id=2531000&d=2`, polled every 2 min). That's fresher and
    self-consistent, unlike LA Rain's 5-min summary, which lagged ~15-20 min and computed 15m/30m on a different
    schedule. Season still comes from the summary (`/api/gauges`). Rates are 15m x 4 and 30m x 2, in in/h.
    Tip timestamps are Pacific local time, so HA's time zone must be America/Los_Angeles.
    Changes reload with `rest.reload` and `template.reload`, no restart needed.
- `dashboards/rain-el-segundo.json`: a copy of the **Rain** sidebar dashboard (`/rain-el-segundo`, sections view). It has the
  current totals and rates, a 7-day rain-per-day chart, range buttons (1h / 12h / 24h / 3 days), and a cumulative
  mode toggle (from chart start / season total). Each range shows a cumulative line and 15m-rate bars. The live copy is in `.storage`.
  To restore it, paste the JSON into the dashboard's raw configuration editor.
- `secrets.example.yaml`: the key names only. The real `secrets.yaml` stays on the Pi.

## Rain history backfill
On 2026-12-01 HA's statistics for all 11 rain sensors were backfilled 7 days (2026-11-24 12:00 to
2026-12-01 12:00 PST) from the county's own tip log, using `tools/rain_backfill_build.py`. These are hourly
long-term statistics (mean/min/max, and state/sum for Season), not 5-minute state history. The Rain dashboard's
statistics-graph cards show them. All 11 rain sensors are set to 2 decimals through the entity registry
(display precision), not in the YAML.

## Not committed
`secrets.yaml`, `.storage/`, the recorder database, logs, `*.bak*` backups, and third-party
`custom_components/` (eero, f1_sensor, xiaomi_home) and `www/` cards (reinstall those from their sources).

## Workflow
1. Edit on the Pi (or here and `scp` it over). Then run the config check:
   `docker exec homeassistant python -m homeassistant --script check_config -c /config`
2. Restart: `docker restart homeassistant`
3. Pull the live files into this repo with `.\sync-from-ha.ps1`, review `git diff`, and commit.
