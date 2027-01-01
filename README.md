# Home Assistant config

Config for the Home Assistant on the **8gigapi** (Raspberry Pi, `192.168.4.98`), which runs
`ghcr.io/home-assistant/home-assistant:stable` in Docker with `/config` mounted from
`/mnt/usb1/homeassistant/config`. SSH in as `matt`. The files there are owned by root, so edit them with `sudo`.

**Modules:** [Home](#home) · [Quakes](#quakes) · [Noise and doors](#noise-and-doors) · [Rain](#rain) · [LAX flights](#lax-flights) · [Network](#network) · [Room temps](#room-temps) · [Setup notes](#setup-notes)

## What it does

A Raspberry Pi 4 runs Home Assistant plus a handful of small Python services. Each service collects one kind of data
(seismographs, microphones, rain gauges, aircraft, the mesh Wi-Fi) and writes JSON next to a hand-built page in
HA's `www/`. Each page then shows up as a dashboard tab. Alerts go through Home Assistant automations to the iPhone and
to two Echo Shows running a custom launcher ([echo-show-8-unlock](https://github.com/mattromano/echo-show-8-unlock)).

```mermaid
flowchart LR
  subgraph Sensors
    HAT[Office Pi<br>Sense HAT accelerometer]
    S7[Kitchen phone<br>Quake Node app]
    SH[Echo Shows<br>mic loudness]
    ST[Public seismic stations<br>LAX fire, Playa del Rey]
    GA[LA County rain gauges]
    ADSB[ADS-B aircraft feeds]
    EERO[eero mesh]
  end
  HAT --> DS[desk-sense]
  S7 --> DS
  SH --> DS
  ST --> SR[station-relay] --> DS
  DS --> QV[quake-views] & QE[quake-events] & AW[away-watch]
  GA --> RV[rain-views]
  ADSB --> LR[lax-runways] & LS[lax-spotter]
  EERO --> NV[network-views]
  QV & QE & RV & LR & LS & NV & DM[device-monitor] --> WWW[HA www/ pages]
  DS & LS & AW --> HA[Home Assistant automations] --> PH[iPhone and Echo Show alerts]
```

Screenshots are from the live system, with distances from home, IP addresses and personal calendar items removed.

### Home

The default dashboard. A 24-hour dial shows the hourly chance of rain on the outer ring and the temperature on the inner ring,
with sunrise and sunset marked. Beside it are rooms, lights you can tap or drag, the rain season, the LAX runways, the
network and the F1 schedule. Each section links to its own dashboard.

![Home dashboard](docs/screenshots/home.png)

### Quakes

A home seismograph network, set up for the Manhattan Beach aftershock sequence. Two of our own sensors sit at opposite
ends of the apartment: the Office Pi's Sense HAT (476 samples/s) and an old Galaxy S7 in the kitchen running a small
Android app ("Quake Node"). Two public strong-motion stations nearby (LAX fire station, Playa del Rey) are relayed in
as a measuring stick. Every USGS quake within 125 miles gets checked against the recordings at the moment its shaking
should have arrived, and scored *felt*, *faint* or *not felt*.

![Quakes overview](docs/screenshots/quakes.png)

**Alerts.**
- **Shaking detected in the apartment.** The Sense HAT is above 3 mg for 3 seconds, or a sharp 2-second jolt with
  one second above 10 mg, and another sensor agrees. This goes to the iPhone, and a full-screen card appears on both
  Echo Shows about 10 s after the shaking starts.
- **Small quake likely.** Both public stations spike together (and the LAX one is big or the Office Pi lifts too).
  This is a phone push about 20 s after the shaking, minutes before the USGS apps. It includes a magnitude estimated
  from the LAX fire station's peak (±0.3).
- **USGS follow-up.** Once USGS publishes the quake, it's matched to what the sensors recorded.

**Deep dives.** Every recorded quake gets its own page. It shows each sensor's waveform lined up with P and S picks,
the distance worked out from the S−P gap, our magnitude estimate against USGS, a spectrogram and the numbers. The raw
recordings are saved to the USB disk.

![Quake deep dive](docs/screenshots/quake-event.png)

It also shows which way the ground moved first. The first 0.8 s of the P wave points back toward the epicenter, so
each sensor gets its own estimate of the direction, checked against USGS:

![First-motion direction](docs/screenshots/quake-direction.png)

### Noise and doors

The S7 and both Echo Shows turn their microphones into a few numbers a second: average and peak loudness, plus a low band
(40–250 Hz, where jet roar sits) and a high band (above 2 kHz, voices). No audio is saved or sent. LAX takeoffs are
marked on the chart. The page guesses whether the sliding doors are open from the kitchen's quiet level. While the
fridge compressor hums, it uses the spread above the hum instead, calibrated against labelled door tests. It also compares the
expected loudness of each takeoff, by runway and aircraft class, with what the mics actually heard.

![Noise](docs/screenshots/noise.png)

### Rain

Two LA County ALERT tipping-bucket gauges (El Segundo and Stevenson Ranch), read through the
[LA Rain](https://github.com/pachterlab/larain) API. The page covers the last storm tip by tip, lightning from the
GOES-18 satellite, a rainfall explorer, the NWS forecast, a storm log, the season against last season, and a
calendar of rain days.

![Rain report](docs/screenshots/rain.png)

![Storm log and season race](docs/screenshots/rain-storms.png)

### LAX flights

**South runways.** ADS-B tracking of the LAX south complex: takeoffs from 25L/25R and landings on 7L/7R. It shows
what's moving now (airline, destination, aircraft, photo), recent movements, the busiest airlines today and the
day's heavies.

![LAX south runways](docs/screenshots/lax-runways.png)

**Go-arounds.** Aborted landings are counted against a 90-day baseline. The page shows the typical number by this time of day, the rate per
1,000 approaches and the monthly seasonality.

![Go-arounds](docs/screenshots/lax-goarounds.png)

**VIP and special aircraft.** Phone alerts for Air Force One and other government jets, military, emergency squawks
(7500/7600/7700) and rare types on any LAX runway. Takeoff alerts are timed so they arrive as the plane becomes
audible at home.

![VIP and special aircraft](docs/screenshots/lax-spotter.png)

### Network

**History.** From the eero mesh: data per day, who used it, top devices, busy hours and the eero's automatic speed
tests.

![Network history](docs/screenshots/network.png)

**Devices.** CPU, RAM, temperature, load, disk and uptime for every device that will report them, with 24-hour charts.
It covers the two Pis (local and SSH), the Echo Shows, the S7 and the Google TV (ADB), the Hue bridge (its API) and a
ping for the rest. Device-specific checks include Pi under-voltage and throttling, the phone's battery, whether the
Echo Shows' app is running and still has its mic permission, and how many Hue lights are reachable.

![Devices](docs/screenshots/devices.png)

### Room temps

Bedroom, living room and office temperature, humidity and pressure over 24 h, 7 d or 30 d.

![Room temps](docs/screenshots/room-temps.png)

### Also here, without a page

- **Away watch** (`away-watch/`, `packages/away_watch.yaml`): while nobody's home, it alerts on signs that someone came in:
  voices on the kitchen mics, a door's pressure jump, footsteps on the seismographs, or a phone joining the Wi-Fi.
- **Echo Show mic guard** (`show-mic-guard/`): the Echo Shows drop the launcher's microphone permission when they
  reboot, so a timer grants it back every 5 minutes.
- **F1 Live**: a timing, lap history, track map and race control dashboard (the `f1_sensor` integration), live
  during sessions. An F1 flag automation mirrors the track flag onto an office light and the TV's light strip.

# Setup notes

## What's here
- `configuration.yaml`, `automations.yaml`, `scripts.yaml`, `scenes.yaml`, `blueprints/`
- `packages/`: loaded by `homeassistant: packages: !include_dir_named packages`
  - `la_rain_dashboard.yaml`: `input_select.rain_range` (1 hour to 90 days), ,
    `input_select.rain_cumulative_mode` (From chart start / Season total) and `input_select.rain_grain`
    (Auto / 5 min / Hourly / Daily), set by the buttons on the Rain dashboard. Reload with `input_select.reload`, no restart needed.
  - `la_rain_gauge_stevenson_ranch.yaml`: the same sensors for **Stevenson Ranch**, LA County gauge 2541100 (the county
    calls it "Castaic Junction"), `sensor.rain_stevenson_ranch_*`, plus `season_normal` (LA Rain's full-season average)
    and `percent_of_normal`. Its bucket is 0.04 in per tip.
  - `la_rain_gauge.yaml`: El Segundo rain from the rain-views service (`:8770/data.json`, every 3 min). Since 2026-12-28 the
    source is a public Ambient Weather Network station; LA County gauge 2531000 (El Segundo Yard) stays as the cross-check
    (`sensor.rain_el_segundo_county_*`), and an alert fires when the station goes quiet or misses rain the county caught.
    Rates are 15m x 4 and 30m x 2, in in/h. Reload with `rest.reload`, `template.reload` and `automation.reload`.
  - `nearby_weather.yaml`: stale sensors and alert (30 min) for the two stations in the Home dashboard's Nearby weather
    section. The stations themselves are added in the UI: Settings > Devices & services > Ambient Weather Network.
- `dashboards/rain-el-segundo.json`: a copy of the **Rain** sidebar dashboard (`/rain-el-segundo`, sections view). It has the
  current totals and rates, a 7-day rain-per-day chart, range buttons (1h to 90 days), and a cumulative
  mode toggle (from chart start / season total). Each range shows a cumulative line and 15m-rate bars. The live copy is in `.storage`.
  To restore it, paste the JSON into the dashboard's raw configuration editor.
- `secrets.example.yaml`: the key names only. The real `secrets.yaml` stays on the Pi.

## Home dashboard (the default)
`tools/overview_dashboard_build.py` generates `dashboards/overview.json`: the **Home** dashboard (`/home-glance`),
set as the default dashboard in Settings → Dashboards so it opens instead of HA's built-in Overview.

Its main tab is **`home-views/index.html`**, one full-height page served from `www/home/` (no service; copy the file
to `/mnt/usb1/homeassistant/config/www/home/index.html`, then bump `PAGE_VERSION` in the build script and re-save,
since HA's `/local` caches for 31 days). It reads live state from the parent HA page (same origin, `home-assistant`
element's `hass`: states, history, light services), and history from the JSON the Pi's services already publish:
`/local/rain/data.json`, `/local/lax/state.json`, `/local/network/data.json`. One feed failing only blanks its section.
- A 24-hour dial (rolling from now): NWS hourly chance of rain as the outer ring, temperature as the inner ring,
  night shaded from `sun.sun`, sunrise/sunset marked. Hover an hour for details.
- Rooms with 24 h history, lights (tap to toggle, drag for brightness), rain season race against last season and
  30 days of daily rain, LAX south-runway diagram with the active flow, busiest airlines and latest departures
  (logos from pics.avs.io), 30 days of network use, key devices online, and the F1 countdown and standings.
- Times are always shown in Pacific. Colours: blue `#4c9be0` / amber `#c98222` on the dark surface (light theme
  `#2f72b8` / `#b86e12`), checked with the dataviz palette validator. Fonts: Barlow / Barlow Condensed from Google
  Fonts, with system fallbacks. Section links navigate the HA page itself.

The **Tiles** tab (`/home-glance/tiles`) keeps the native card version: a strip of badges (presence, outside, room temps, internet, rain 24h, LAX today, next F1, sunset/sunrise) and one
section per system: Home (forecast, rooms, 24 h chart), Nearby weather, Lights (room brightness, scenes, TV), Rain, Network,
Devices (are the Pis, Echo Shows, Hue Bridge and PC online), LAX runways and Formula 1. Each section heading opens
that system's own dashboard. Tiles that only matter sometimes (raining now, lightning, eero updates, live F1
session) are hidden until they apply.
- `packages/lax_runways.yaml`: LAX sensors from the tracker's `state.json` (port 8771): movements and go-arounds today,
  flow, aircraft nearby, latest movement. Reload with `rest.reload`.
- `packages/overview.yaml`: `sensor.home_network_data_this_week` in GB (the eero sensor stays in bytes because the
  Network dashboard's chart divides it itself).
- To save: run the script, then send its commands over HA's websocket. The API token is `/etc/kitchen-ha/api_token`
  on the Pi (root-only).
- To go back to HA's built-in Overview: Settings → Dashboards → Overview → Set as default.

## Rain history backfill
HA's statistics for all 11 rain sensors are backfilled from 2026-09-01 to 2026-12-01 12:00 PST (when HA's own
recording took over), built from the county's bucket-tip log by `tools/rain_backfill_build.py`. These are hourly
long-term statistics (mean/min/max for windows and rates; state/sum for Season), not 5-minute state history.
Season is rain since Oct 1 (the county's water year), so it resets on Oct 1; its `sum` runs continuously
on HA's own baseline. The county page keeps about 500 days of tips if a longer backfill is ever wanted.
All 11 rain sensors are set to 2 decimals through the entity registry (display precision), not in the YAML.

## Rain dashboard
`tools/rain_dashboard_build.py` generates `dashboards/rain-el-segundo.json` and the websocket commands that save it.
Ranges: 1h / 12h / 24h / 3d / 7d / 30d / 90d. Cumulative is from chart start (statistics `sum`) or the season total.
The rate bars are 5-min or hourly averages up to 7 days, and the daily peak 15m rate for 30 and 90 days.

## Gauges
Two LA County ALERT gauges: **El Segundo Yard** (2531000, 0.01 in per tip) and **Stevenson Ranch** (2541100, county
name "Castaic Junction", 0.04 in per tip, has a season normal). Both season sensors read the rain-views service
(rain since Oct 1 from the tip log), not LA Rain's summary, which lags the tips by 10-20 minutes. The Rain dashboard's main tab switches between them with
`input_select.rain_gauge`; the report page has its own gauge switch (`?gauge=<id>`, remembered per browser).
Both have 90-day HA statistics backfills (Stevenson Ranch's: `tools/rain_backfill_build.py <dir> 2026-12-01T15:00 8.98`)
and a Blitzortung entry (25 mi): `sensor.el_segundo_yard_lightning_*`, `sensor.stevenson_ranch_lightning_*`.
5-minute (short-term) statistics were backfilled for the last 10 days with `tools/rain_shortterm_backfill.py`, run
on the Pi with HA stopped (HA's import API only takes hourly rows). DB backup from that run:
`/mnt/usb1/homeassistant/config/backups/db-20261201-163434`.

## Local weather page (`weather-views/`)
The **Weather** sidebar dashboard (`/local-weather`, copy in `dashboards/local-weather.json`) frames `/local/weather/index.html`:
current conditions, a wind compass, charts for 24 hours to 30 days, today against the last 30 days, wind roses and daily highs and lows.
- `weather-views.service` (user `matt`, stdlib only) reads public Ambient Weather Network stations every 5 min into
  `/mnt/usb1/weather-views/weather.db` and writes `now.json` and `hist.json` to `www/weather/`. The first run loads 90 days.
- Stations are listed in `~/.config/weather-views/stations.json` on the Pi (format in `weather_views.py`), not in this public repo.
- Install or update: `scp -r weather-views matt@192.168.4.98:~/` then `ssh matt@192.168.4.98 'sh ~/weather-views/install.sh'`.
  After editing the page, bump `?v=` in the dashboard.

## Rain views service (`rain-views/`)
A small Python service on the 8gigapi (`rain-views.service`, user `matt`, stdlib only) keeps the gauge's tip log
and the NWS forecast fresh and publishes one page with eight views: this storm, rainfall explorer (range,
granularity 5 min to daily, amount/rate/cumulative), forecast (chance of rain, NWS rain amounts, hourly strip),
storm log, season race, calendar, storm intensity and rain clock.
- Sources: county 500-day tip log (daily), LA Rain 48h tip feed (every 3 min), NWS LOX 149,40 (every 30 min).
- Output: `www/rain/index.html` + `data.json` (El Segundo) and `data_2541100.json` (Stevenson Ranch), served by HA at `/local/rain/`, and the same folder on port 8770
  with no-cache headers for the Echo Shows (HA's `/local` sends `X-Frame-Options: SAMEORIGIN` and caches 31 days).
- URL options: `view=<storm|rainfall|forecast|storms|race|calendar|intensity|clock>`, `embed=1`, `theme=dark|light`,
  `skin=ha` (HA's own background and card colors).
- Lightning distances are measured from home, not the gauge. Home locations live only on the Pi in
  `~/.config/rain-views/homes.json` (`{"<gauge id>": {"label", "lat", "lon"}}`, geocoded with the US Census geocoder);
  the page only gets a map center rounded to 2 decimals. The map behind the lightning compass uses USGS National Map
  topo tiles (public domain, no API key; CARTO now needs a key and OSM's servers block apps like this).
- The Rain dashboard's **Report** tab (`/rain-el-segundo/report`) shows the full page in one full-height frame;
  the main tab links to it with an "Open rain report" button. After editing `index.html`, bump
  `PAGE_VERSION` in `tools/rain_dashboard_build.py` and re-save the dashboard.
- Install or update: `scp -r rain-views matt@192.168.4.98:~/` then `ssh matt@192.168.4.98 'sh ~/rain-views/install.sh'`.
- **Station source** (`rain-views/station.py`): a gauge listed in `~/.config/rain-views/station.json`
  (`{"<gauge id>": {"mac", "name", "counter", "lat", "lon", "since"}}`, kept on the Pi, not in this public repo) takes its rain
  from that Ambient station. Load its history once with `python3 station.py <gauge id>`, then restart the service. Without
  the file or the loaded history, the gauge uses its county tip log.
- **Heavy-rain alert** (`rain-views/heavy.py`, `packages/heavy_rain.yaml`): reads the station's live feed every minute and fires
  at 0.10 in within 15 minutes, once for every burst (over after 10 min below 0.05 in). A backup station takes over when the main one is
  silent for 10 min. Goes to the phone and bell through `script.notify_matt`; the Echo Shows long-poll `:8770/alert` for their card.
  Settings are on the Pi only (`~/.config/rain-views/heavy.json`: backup station and webhook id, same id as `heavy_rain_webhook`
  in secrets.yaml). Test: `curl -X POST 'http://192.168.4.98:8770/alert/test?phone=1'`; health: `:8770/alert/status`.
- **Live rain rate** (`now.json`, written by `heavy.py` every minute; `packages/rain_now.yaml`): `sensor.rain_el_segundo_rate_now` (in/h over
  the last 5 min, 10 in light rain; the middle reading of the main station and the `near` ones in heavy.json), `sensor.rain_el_segundo_coming` (radar) and `binary_sensor.raining_in_el_segundo` (rain in the last 15 min). Shown only while it rains on
  the Rain dashboard (gauge), the rain report, the home page and Tiles tab, the TV rain screen and the Echo Shows.
- **Radar early warnings** (`rain-views/radar.py`, `neighbours.py`): while it is stormy, reads NOAA's MRMS rain rate every 2 minutes and
  follows the storm's motion back from home. Two levels, phone only: **likely in about X min** (radar corrected by what ~40 public
  stations measured in the last half hour, with a sound) and **possible in about X min** (radar alone, silent). Every new burst
  warns. Replay on 29 bursts: 18 warned, 16 min ahead (median), with 18 wrong "possible" warnings and no wrong "likely" ones.
  Station list, map box and `home` are in heavy.json on the Pi.
  `~/.local/state/rain-views/heavy-log.jsonl` keeps every warning and real alert, to score it at the end of the season.
- `mockups/rain-views.html` is the static mockup the page grew from.

## Lightning
- **Blitzortung** (custom integration, `custom_components/blitzortung`, v1.9.0 from mrk-its/homeassistant-blitzortung):
  entry "El Segundo Yard" at the gauge's coordinates, radius 25 mi, 120-minute window. Sensors
  `sensor.el_segundo_yard_lightning_counter` / `_distance` / `_azimuth`, shown on the Rain dashboard's main tab.
  It streams strikes over MQTT from blitzortung.ha.sed.pl, so history starts when it was installed (2026-12-01).
- **GOES-18 GLM** (`rain-views/lightning.py`): flashes from NOAA's satellite lightning mapper, kept within 100 km of
  the gauge and shown on the Report tab (Lightning view, storm strip, storm-log column). About 30 MB per scanned
  hour, so it only scans live while it's raining or NWS shows 30%+ rain chance or thunder in the next 3 h, and
  backfills this water year's storms (2 h either side). Unscanned time is shown as "not checked".
  Needs `python3-h5py` (installed by `install.sh`).

## LAX runway tracker (`lax-runways/`)
Service on the 8gigapi (`lax-runways.service`, port 8771, stdlib only) that polls adsb.fi every 8 s for aircraft
around LAX (adsb.lol as fallback only: without a key it allows 500 requests a day, which the tracker ran out of on 2026-12-01) and shows/logs **takeoffs from 25L/25R**, **landings on 7L/7R** (east / over-ocean flow) and
**go-arounds** on either (an approach that climbs away before touching down). Landings on 25 and takeoffs from 7 are
followed internally only to catch go-arounds. Runways are told apart from OurAirports threshold coordinates; a plane only seen far out on the extended
centerline falls back to LAX's usual west-flow use (departures 25R, arrivals 25L).
- `flow` in `state.json` is the direction now: the last 5 takeoffs within 45 minutes (landings if there were none), on any south runway.
- Enrichment (cached): adsbdb.com for airline and aircraft (type, registration, owner, photo).
- Routes (`routes.py`), cheapest first, since free crowd-sourced route data is almost always a stale leg for LAX
  (0 of 9 matched on 2026-12-01):
  1. **AirLabs** schedule boards (optional key; free plan, 30 requests a day cap) matched by flight number.
  2. **Learned routes** by ADS-B callsign, shown as the flight's usual route: the follower keeps looking up each
     25L/25R departure on adsb.lol (one batched request every 2 min) until it lands, and **OpenSky Network** (free
     account) supplies yesterday's LAX departures and arrivals each night after 3 AM (the only free source of origins).
  3. adsbdb's route, only when it includes LAX.
  4. **FlightAware AeroAPI** as a last resort for flights nothing else knows, capped at 25 a day / 600 a month to stay
     inside the ~$5 monthly free credit.
  Credentials: `lax-runways\set-lax-secret.ps1 opensky|flightaware|airlabs` writes root-only files on the Pi
  (`/etc/lax-runways*.env`); none are in this repo. `airports.json` (OurAirports) turns codes into cities.
- Logos: pics.avs.io by IATA code. Photos: airport-data.com links from adsbdb.
- Output: `www/lax/index.html` + `state.json` (HA's **LAX** sidebar dashboard, `/lax-runways`), and port 8771 for the
  Echo Shows' live card. Movement log and lookup cache live on the USB drive in `/mnt/usb1/lax-runways`.
- Install or update: `tar cf - lax-runways | ssh matt@192.168.4.98 'tar xf - && sh ~/lax-runways/install.sh'`.

### Go-around tracker (added 2026-12-03)
The LAX page's **Go-arounds on the south runways** section compares today's count with comparable days. The Home page's
LAX section and `sensor.lax_go_arounds_today` / `sensor.lax_go_arounds_typical_by_now` show the same numbers.
- **Every movement is recorded.** Since 2026-12-03 the tracker writes every finished movement, including the 25L/25R
  landings it doesn't show, to `/mnt/usb1/lax-runways/events.jsonl`. It also counts successful polls per day in
  `coverage.json`, so days with feed outages (under 90% coverage) are left out.
- **Military go-arounds are counted separately.** These are nearly all C-17 practice approaches.
- **Anonymous `~` tracks are ignored.** They are TIS-B/MLAT copies of planes that are already tracked.
- **History: `backfill.py`.** It downloads adsb.lol's daily archive, one UTC day per release (about 3.5 GB) from
  `github.com/adsblol/globe_history_<year>`, ODbL. It keeps the points near LAX, replays them through the same
  detector at the live 8-second rate, and writes `/mnt/usb1/lax-runways/archive/<utc day>.jsonl`. The download is
  then deleted. A day takes about 6–10 minutes on the Pi, and the next download overlaps the current scan.
  `python3 backfill.py 2026-11-01 2026-11-30` backfills a range, `--back 30` the newest 30 days. Re-runs skip days
  already done. For big ranges, run it on the PC instead: it downloads far faster than the Pi on Wi-Fi, and 8 days
  at once took about a minute per day. Set `LAX_STATE_DIR` / `LAX_HISTORY_DIR` to local folders and
  `GITHUB_TOKEN=$(gh auth token)` (anonymous GitHub API calls stop after 60 an hour), then `scp` the `archive/*.jsonl`
  files to `/mnt/usb1/lax-runways/archive/` on the Pi. The tracker picks them up within 5 minutes. As of 2026-12-03 the
  archive covers 2026-09-03 to 2026-12-03: about 1 go-around a day, or 2.6 per 1,000 approaches.
- **Comparing days: `goarounds.py`.** With less than a year of history, today is compared with every complete day.
  After that, it uses the same ±3 weeks in earlier years plus the last 4 weeks. The comparison uses the count by the
  same time of day, a typical full day, the rate per 1,000 approaches (worldwide norm: 1–3), and the share of
  comparable days with fewer go-arounds by now. A monthly rate chart (seasonality) appears once 3 months have
  20+ days each.
- **Checked against the live log.** On UTC 2026-12-03 the replay caught both airline go-arounds the live tracker
  saw (AAL1996 and AAL1663), within seconds of the live times. It also matched 109 of the 110 takeoffs logged live.

- **Reverse ops alert** (`Ops` in `lax_runways.py`, `packages/lax_runways.yaml`): phone and bell when LAX switches to east operations and back.
  Three takeoffs in a row the other way, by different planes; helicopters and landings are ignored. Replayed on Dec 3-31, 2026: both real
  switches, known 5 to 6 minutes after the first eastbound takeoff, and no false ones. `sensor.lax_operations` is `normal` or `reverse`.

## Network dashboard
`tools/network_dashboard_build.py` generates `dashboards/home-network.json` (the **Network** sidebar dashboard,
`/home-network`, sections view) and the websocket commands that set it up: register the card, create the dashboard,
save the config. All data comes from the **eero** integration.
- The **History** tab (below) opens first. The **Network** tab is the live view.
- Sections: **Data used this week, by device** (full width), Internet (status, public IP, clients, speed gauges, Run
  speed test, 30-day speed-test chart), eeros (status, clients, firmware, devices per eero), Key devices (Echo Shows, Pis, Hue, PC, and a
  24 h Wi-Fi signal chart with weak/fair bands), All devices (online first, then by signal), Controls (guest network,
  guest QR, eero restarts, each behind a confirmation).
- Colours are colour-blind safe (Okabe-Ito): blue = good/online, orange = weak/offline. Don't use red vs green.
- eero client entities are named after each device's first hostname, not its eero nickname. The Show 5 is
  `amazon_04cc23ce8`, the Show 8 is `linux`, the Office Pi is `4gigpi`, and `android_3c66…` is the Chromecast.
  The `KEY` and `NICK` tables in the script map them to readable names. eero's IP sensor can lag behind a DHCP change.
- **Data used this week, by device**: `network-views/network-usage-card.js`, a small custom card (no dependencies)
  installed to `www/network/` by `network-views/install.sh` and registered as `/local/network/network-usage-card.js?v=1`.
  It finds every `sensor.*_data_usage_week` client sensor itself and draws download and upload bars per device,
  biggest first, with the whole-network total; tap a row for its history. Display names: `USAGE_NAMES` in the build script.
  The sensors come from the eero integration's options: Activity, Clients, `data_usage_week` (one extra eero API call
  per poll). That option only shows when the client filter lists at least one device, so the wireless filter
  excludes `d4:94:a9:1d:f0:4c` (an offline random MAC). New client sensors get long ids with the network name in them;
  rename them to `sensor.<base>_data_usage_week` to match the other client entities.
  The per-eero `data_usage_week` sensors only count each eero unit's own traffic, so they aren't charted.
- **Local fix to the eero integration** (v1.8.1, not committed, lost on a HACS update): in
  `custom_components/eero/api/__init__.py` `define_period()`, the week start is
  `now - relativedelta(days=(now.weekday() + 1) % 7)`. Without `% 7`, on Sundays it asks for the previous
  (finished) week, so the weekly sensors freeze all Sunday and jump on Monday.
- **ApexCharts card** v2.2.3 (RomRider/apexcharts-card release asset `apexcharts-card.js`,
  sha256 `346780707773fb90c45e9eeaf8acb010d16a8089e86563a242cc4e1d8995f718`) in `www/apexcharts-card/`,
  registered as the Lovelace module `/local/apexcharts-card/apexcharts-card.js?v=2.2.3`.

## Network history (`network-views/`)
A small service on the 8gigapi (`network-views.service`, user `matt`, stdlib only) that collects history from the
eero cloud API every 30 minutes and writes `www/network/index.html` + `data.json`. The Network dashboard's
**History** tab (`/home-network/history`) shows it full height. Charts: data per day (download/upload), who used it
per day (top 7 devices + everything else, 60 days), top devices (30 days), busy hours (weekday x hour heatmap) and
speed tests. Hover any bar or cell for exact numbers.
- Backfill: on the first run it pulls everything eero keeps (hourly usage back to eero's limit, about 3 months, and
  per-device totals per day). After that it refreshes the last 3 days each run. Its store
  (`/mnt/usb1/network-views/store.json`) keeps everything, so history grows past eero's window.
- Auth: an eero session in `/etc/network-views.env` (`EERO_SESSION=...`, root-only, read by systemd), copied from the PC
  by `network-views\set-eero-session.ps1` (it reads `%USERPROFILE%\.eero\session`, created by the
  echo-show-8-unlock repo's `scripts\eero.py login`). Never committed. If the log says the session expired, sign in
  again on the PC and re-run the script.
- **If every eero entity goes unavailable:** check `home-assistant.log` for `error.session.revoked`. eero revoked the
  integration's login on 2026-12-01, and the integration (v1.8.1) has no re-auth flow. Deleting and re-adding it
  would undo the entity renames. The fix that day: back up `.storage/core.config_entries`, `docker stop homeassistant`,
  put a working session token into the eero entry's `data.user_token`, then `docker start homeassistant`. The integration,
  the network-views collector and the PC's `eero.py` now share one session. After a fresh `eero.py login`, update all
  three (`set-eero-session.ps1` covers the collector).
- Device names: eero's nickname or hostname, with readable overrides in `RENAME` in `network_views.py`.
- Install or update: `scp -r network-views matt@192.168.4.98:~/` then `ssh matt@192.168.4.98 'sh ~/network-views/install.sh'`.
  After editing `index.html`, bump `HISTORY_VERSION` in `tools/network_dashboard_build.py` and re-save the dashboard.

## Desk knocks and desk seismograph (`desk-sense/`, Office Pi)
A service on the **Office Pi** (4gigpi, `192.168.4.34`, user `pi`, Raspbian 11 32-bit) that reads the Sense HAT's
LSM9DS1 accelerometer directly over I2C (FIFO, 476 Hz, +/-4 g; the gyro is switched off) and does two things:
- **Knocks.** A knock is a sharp jolt (>= 0.02 g) that's over within 0.25 s; a bump makes the desk ring for 0.3 s or
  more. Knocks under 0.7 s apart are grouped. Calibrated on 2026-12-04: knocks peaked 0.03-0.11 g and lasted
  0.05-0.25 s; bumps peaked 0.15-0.5 g and lasted 0.28-1.1 s. The LED grid flashes what it saw (single: a dim blue row,
  double: blue, triple: sky blue, bump: dim orange). `packages/desk_sense.yaml`: **double knock toggles
  `light.office_office`, triple knock steps through Concentrate, Bright, Dimmed** (`input_select.office_knock_scene`).
- **Seismograph.** The three axes are band-passed to 1-15 Hz (quake shaking; drops gravity and knock clicks). Each
  second it writes peak, RMS and STA/LTA (this second vs the last ~30 quiet seconds) to InfluxDB (`seismo`, `seis`,
  on the 8gigapi) and appends the waveform, averaged to 119 Hz, to `~/desk-sense/wave/YYYYMMDD-HH.bin` (about 58 MB a
  day). Background was about 2-3 mg (1 mg = 0.001 g) with the desk in use. On 2026-12-04 the Pi moved to the office
  floor, under the bed, and the S7 phone took its old spot; a 10-minute quiet baseline there gave the Pi a median of
  1.3 mg per second (p99 2.0, max 2.2) and the phone 1.8 mg (p99 3.1, max 4.0). Shaking 4x above background that lasts
  2 s or more goes to the desk-shake webhook (logbook; a notification at 10 mg or more).
- **USGS check.** Every 5 minutes it pulls quakes in a fixed LA box from the USGS feed (no home location is sent),
  keeps those within 200 km, and once the shaking should have arrived it scores the recording like for like
  (`quakecheck.py`): the loudest second between the predicted P arrival and the S coda (6.0 and 3.5 km/s), divided
  by the loudest second ordinary noise gives in a window that long (the median over the 10 minutes before). Noise
  scores about 1: **felt** at 3x. Below that the Pi's score is mostly background, so the stations decide: **faint**
  if one of them recorded it (3x its own noise, `quake_station_seen`), else **not felt**. Only felt quakes adjust
  the magnitude fit, and estimates are given to 0.01. The public stations in `quake_reference`
  (config.json) are the measuring stick: they sit about 30x below the Pi's noise, so if their loudest second was
  under a quarter of the Pi's noise the Pi can't have felt it, and the verdict is `not felt` with a `why`. Each
  check stores every station's score too (`stations`), shown on the Quakes page. Results go to `~/desk-sense/quakes.json` and the desk-quake webhook (logbook; felt ones notify).
  Expect roughly M3+ at ~10-15 km to register (a few mg), M2 to sit in the noise. A desk amplifies footsteps and typing,
  so a floor spot would hear smaller quakes; the knocks need the desk.
- **Estimates.** Intensity (MMI) from the peak shaking (Worden et al. 2012, California; the desk amplifies, so it
  reads a little high). Magnitude from `log10(peak g) = a + b*M - log10(distance)`, fitted to the quakes the desk felt
  (`~/desk-sense/calib.json`; starts as a guess and fits the slope once 8 quakes span a magnitude). A local detection
  assumes the distance of recent felt quakes (the Manhattan Beach aftershock zone, ~15 km).
- **Second sensor.** The Quake Node app on a spare Galaxy S7 edge (echo-show-8-unlock repo, `app/quake-node`) filters
  its accelerometer to the same 1-15 Hz and posts per-second rows `[epoch_s, peak_mg, rms_mg, n, screen_on]` to
  `POST :8768/remote` as soon as each second is complete (Quake Node 0.5.0: about 0.7 s after it ends; earlier
  versions every 10 s). They are logged to `~/desk-sense/remote/<dev>-YYYYMMDD.jsonl`; `GET /remote` shows
  the latest rows and how old they are.
- **Public stations** (`station-relay/`, runs on the 8gigapi). Caltech/USGS strong-motion stations near home stream
  continuously through SCEDC's public FDSN service, a few seconds behind real time. `station_relay.py` polls
  each station every second (one loop per station; SCEDC is 3-5 s behind, so rows reach the Pi ~4 s (Playa del Rey)
  and ~6.6 s (LAX) after the fact), computes the same per-second 1-15 Hz peak/RMS in mg (each channel's own sensitivity; only
  seconds all three axes cover, no filtering across gaps, 10 s to settle) and posts them to `POST :8768/remote`, one
  device per station. `station_relay.py backfill N` writes the last N days to day files for `~/desk-sense/remote/`.
  The station list lives in `station_relay.json` on the 8gigapi (not committed; `station_relay.example.json` shows
  the shape). Only stations with continuous public data work: triggered-only networks (CSMIP `CE`) have none.
- **Quarter-second alert** (`fastrule.py`, since 2026-12-07). The Pi keeps each 0.25 s's peak shaking, and Quake Node
  0.6.0 posts the phone's own quarter peaks as they finish (`"fast"` in its `/remote` posts, arriving ~0.3 s later). The
  moment the Pi has at least 2 quarters at 4 mg or more within 1.5 s **and** the phone has one at 4 mg or more received
  in that window (peaks within 5x), the local alert goes up: about 1 s after the shaking reaches home. Replaying 48 h of
  both raw waveforms (2026-12-05 to 12-07) it fired for exactly the two felt quakes and nothing else. The alert then
  fills in as evidence lands, each step a new `stage` (and an HA webhook that updates the same iPhone notification):
  `detected` -> `stations` (LAX fire / Playa del Rey over their `alert_sensors` mg and ratio, ~3-5 s later) ->
  `distance` (the quake's distance from the LAX fire station by its S-P gap, ~10-13 s; shown only: it is measured from
  LAX, not home, so the magnitude keeps the assumed distance - on 12-07 16:43 LAX said 11 km, home was 15.9 km) -> `usgs` (USGS polled every `usgs_fast_s` = 10 s while an alert is open; confirmed as soon as a quake
  whose P arrival is within 30 s shows up). If both stations have their seconds through 8 s after it and stayed under
  `station_withdraw_mg` (0.3 mg) it is `withdrawn`: the Echo card says "Not an earthquake" and closes, and HA removes
  the notification. The per-second rule below still runs and adds its sensor to the same alert (`also`). A shake that a local alert covers is
  posted with `local_alert: true`, so HA's shake notification doesn't ring a second time.
  `GET /alert?wait=25&have=<id>:<rev>` holds the request until the alert changes (Kitchen Home 0.11.0 long-polls it),
  `/remote` shows the phone's `last_fast`, and `POST /alert/test-flow` walks a test alert through every stage.
- **Alerts** (`/alert`, long-polled by Kitchen Home 0.11.0's full-screen card on both Echo Shows; see the
  echo-show-8-unlock repo). A per-second local alert needs **the Sense HAT and at least one other live sensor to agree**
  (`agree.py`): the Sense HAT at 3 mg or more for 3 seconds in a row, and another sensor at or above its own threshold
  for 3 seconds in a row, overlapping in time, with peaks within its allowed ratio. Each sensor in `alert_sensors`
  has its own `mg`, `ratio`, `skew` and `secs` (its run length; default the Sense HAT's): the phone is built in (5 mg for
  1 s, peaks within 5x, 2 s skew), the stations go in the Pi's `config.json` (2 s each). Over 12 days (2026-12-04 to
  12-07) Pi + phone caught all 3 felt quakes 7-8 s after origin and agreed with none of 59 household shakes. A bump, footsteps, or someone moving one sensor shakes only that one, so it is still logged as a shake
  but can't raise the alert. The Pi checks every second and waits up to 45 s. A sensor is live while its newest
  row is under 60 s old; if none is, the Sense HAT's 3 mg / 3 s rule alerts alone (the alert's `agree` says
  `fallback`). `/status` shows each sensor's age. The alert starts as
  "detected", then becomes "confirmed" when USGS posts a matching quake the desk felt (within 90 s of
  the predicted arrival), or "unconfirmed" after 10 min. A USGS quake the desk felt (3x background), or any M3.0+ within 30 km,
  raises a "confirmed" alert by itself. The USGS real-time feed (last hour, worldwide summary) is checked every 30 s.
  Test: `curl -X POST http://192.168.4.34:8768/alert/test`, then `.../alert/clear`.
- **Storage, off the SD card** (since 2026-12-04). `~/desk-sense/wave` and `~/desk-sense/remote` are RAM folders
  (tmpfs, 192 MB and 64 MB, two lines in the Pi's `/etc/fstab`, owned by `pi`). `archive-sync/` on the 8gigapi copies
  their new bytes to `/mnt/usb1/seismo-archive/` every 10 min and then removes from the Pi what is archived and old
  (waveforms after 48 h, sensor logs after yesterday). A power cut loses at most ~10 min; a reboot starts the folders
  empty, which desk-sense copes with (quakes it has no recording for are marked "before start"; the page's "since" is
  kept in `started.json`). If the 8gigapi is away, desk-sense trims its own folders (`wave_max_mb`, `remote_max_mb`,
  oldest first), and a write to a full folder is skipped, never stopping detection. The per-second stats go to InfluxDB
  1.8 on the 8gigapi (`seismo-influx.service`, Docker, data on the USB disk; config.json `"influx"`); a failed write
  stays queued (a day of seconds) and is retried, so a restart of the 8gigapi loses nothing. The Pi's own InfluxDB is
  stopped and disabled. Detection, knocks and alerts run on the Office Pi alone; nothing on that path waits on the
  network.
- HA: `sensor.desk_shaking` (peak mg over the last minute, attrs: background, last knock/shake) and
  `sensor.desk_last_quake` (verdict, attrs: mag, place, distance, peak, SNR), REST from `:8768/status` and
  `/quakes/latest`. Also `/quakes` (all checked), `/wave?t=<epoch>&before=10&after=40` (3-axis g at 119 Hz, the last
  48 h) and `/remote?n=<rows>` (each other sensor's latest rows, up to the last 600 s).
- Webhook ids are random and live in `secrets.yaml` (`desk_*_webhook`) and the Pi's `~/desk-sense/config.json`
  (not committed; `config.example.json` shows the shape).
- Tests: `python3 desk-sense/test_agree.py` (synthetic cases; pass an Influx `seis` export and a phone `.jsonl` to
  replay real data too).
- Install or update: `scp -r desk-sense pi@192.168.4.34:~/` then `ssh pi@192.168.4.34 'sh ~/desk-sense/install.sh'`.
  It needs `python3-numpy`, `python3-scipy` and `python3-smbus` (already on the Pi) and I2C enabled.

## Galaxy S7 retired (2026-12-30)
The kitchen phone was unplugged (its accelerometer and barometer had been glitching since Dec 6). To bring it back:
- `retired/s7_charger.yaml` to `packages/` (on the Pi it is `packages/s7_charger.yaml.off-20261230`) and `sudo systemctl enable --now s7-battery.timer`.
- `RETIRED` in `quake-views/collector.py`, `PHONE_ON` in `quake-events/quake_events.py`, the commented `s7` entry in
  `device-monitor/devmon.py`, `office-phone` in `packages/desk_sense.yaml`'s feed list, and `alert_sensors` in the
  Office Pi's `~/desk-sense/config.json` (backup there: `config.json.bak-20261230-s7`).

Without it: the Noise tab judges doors and planes from the Kitchen Echo Show, fridge runs aren't detected, and away watch
has no door signal and only that one kitchen mic, so in practice it rests on Wi-Fi joins. The sections below describe the old setup.

## Galaxy S7 quake node battery (`packages/s7_charger.yaml`)
The 8gigapi reads the phone's `dumpsys battery` over adb every 2 min (`8gigapi/s7-battery-push`, run by
`s7-battery.timer`; installed in `/usr/local/bin` and `/etc/systemd/system`) and posts it to a local-only webhook:
`sensor.s7_battery` (%, with the raw `temperature_c`), `sensor.s7_battery_temperature` (HA shows it in °F) and
`binary_sensor.s7_charging`. **S7 battery watch** alerts through `script.notify_matt` when the battery is 42 °C or
more for 5 min, 20% or less, or hasn't reported for 15 min. Not built yet: holding the worn battery at 40-70% with the
charger's Gosund plug (Tuya, 192.168.4.39), which isn't in Home Assistant.

## Quake page (`quake-views/`)
The **Quakes** sidebar dashboard (`/desk-quakes`, `dashboards/desk-quakes.json`) shows `www/quakes/index.html` full
height:
- **Right now:** each sensor's live reading, last-minute peak and typical level, and a chart of the last 10 minutes
  (peak shaking per second, log scale) with the 3 mg local-alert line. Refreshes every 5 s. A quake shows on every
  sensor at once; a person nearby shows on one.
- **Movement history:** per-sensor charts for 24 hours (per minute) or 7 days (per 10 minutes): the loudest second
  (shaded) and the typical second (line), with USGS quakes marked.
- How many USGS quakes the Pi has felt, a size-vs-distance chart of every quake checked (where the detection limit
  is), our magnitude estimate against USGS, each quake's shaking strip with the predicted P and S arrivals, and the
  Sense HAT Pi's own shaking events.

`collector.py` (the `quake-views` service on the 8gigapi) only reads from the sensors and writes three files beside
the page:
- `data.json` every 60 s, from desk-sense `/page`.
- `live.json` every 5 s, from InfluxDB on the 8gigapi (`seis` per-second peaks) and desk-sense `/remote?n=600`
  (phones and stations, the last 10 min).
- `history.json` every 5 min, from InfluxDB and the archived `remote/*.jsonl` logs in `/mnt/usb1/seismo-archive`
  (archive-sync), topped up with the live rows.

Install or update: `scp -r quake-views matt@192.168.4.98:~/`, then `ssh matt@192.168.4.98 'sh ~/quake-views/install.sh'`.
Bump the `?v=` in the dashboard after editing `index.html`.

**Noise tab** (`/desk-quakes/noise`, `www/quakes/noise.html` loading `noise-page.html`): room loudness from every mic,
per second. The S7 edge phone (Quake Node) and the Echo Show 8 (Kitchen Home) sit together in the kitchen, by the
sliding door and front door (planes taking off, open doors); the Echo Show 5 is in the office on the other side of the
apartment. Loudness is uncalibrated dBFS, so the page defaults to "above usual" (each device against its own 24 h
median). It shows live tiles and the last 10 minutes, 24 h / 7 day history, a by-hour-of-day profile, and how well each
pair of mics agrees (correlation of per-minute medians). The collector writes `noise.json` (5 s) and
`noise-history.json` (60 s) from the same desk-sense rows (columns 7 and 8).
LAX takeoffs (south runways, from lax-runways' `/mnt/usb1/lax-runways/events.jsonl`) are marked on the live chart,
counted per 10 min / hour under the history chart, and used for "What a takeoff sounds like": each mic's median
loudness from 60 s before to 180 s after a takeoff (5 s bins, dB above its 7-day median).

## Not committed
`secrets.yaml`, `.storage/`, the recorder database, logs, `*.bak*` backups, and third-party
`custom_components/` (eero, f1_sensor, xiaomi_home) and `www/` cards (f1 live-data card, apexcharts-card) (reinstall those from their sources).

## Workflow
1. Edit on the Pi (or here and `scp` it over). Then run the config check:
   `docker exec homeassistant python -m homeassistant --script check_config -c /config`
2. Restart: `docker restart homeassistant`
3. Pull the live files into this repo with `.\sync-from-ha.ps1`, review `git diff`, and commit.
