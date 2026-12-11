# LAX spotter

Phone alerts when something special shows up at LAX: Air Force One and other government VIP jets, military aircraft, emergency squawks and rare types. It covers all four runways: 6L/24R, 6R/24L, 7L/25R and 7R/25L. It runs on the 8gigapi as `lax-spotter.service`, separate from the south-runway tracker in `../lax-runways`. It uses the Python standard library only.

Since 2026-12-10 only 747s and A380s on the south runways (25L/25R, 7L/7R) push to the phone, and not landings on 25L/25R (they come in from the east): see `push_only` in config.json. Everything else is still logged, shown on the dashboard and sent to HA as an event; set `push_only.enabled` to false to push everything again.

## What triggers an alert

| Level | Matches | Alerts |
|---|---|---|
| **VIP** | hex, registration or callsign in `config.json` → `vip`: the VC-25As `adfdf8`/`adfdf9` (82-8000 / 92-9000), the C-32As, callsigns `AF1`, `AF2`, `SAM…`, `EXEC1F`, `VENUS…`, `SPAR…` | **inbound** within 60 nm below 18,000 ft (listed hexes and military records; a callsign-only match is seen from 16 nm) (or *nearby* if it is parked at another field), **on approach** within 15 nm and descending, **landing / taking off** with runway, **landed** |
| VIP, hidden | VC-25A hex seen with **no position** (Mode S only), with its rough receiver area (`rr_lat`/`rr_lon`) or `lastPosition` within 1.5° of LAX | **nearby (position hidden)** |
| VIP-ish | military flag plus a description like C-37 / C-40 / Gulfstream / 737 / 757 | approach, landing and takeoff at LAX only (no 60 nm page, so Point Mugu and March traffic stays quiet) |
| Emergency | squawk 7500 / 7600 / 7700 within 25 nm | once per aircraft per hour |
| Military | `dbFlags & 1`, minus helicopters and the types in `military.ignore_types` (the Coast Guard station at LAX flies MH-65s all day) | landing or takeoff on an LAX runway |
| Rare type | `rare_types` (An-124, Dreamlifter, Beluga, A340s, 747SP/classics, DC-10, …) and `rare_type_callsigns` (747-8I only for DLH / KAL / CCA, because most LAX 747-8s are freighters) | landing or takeoff on an LAX runway |

**About to take off from 25L/25R (deck heads-up):** any of the above on the ground, taxiing east on the parallel taxiway toward the 25L/25R departure end (within 2.5 km) or holding short there, gets an "about to depart 25R" push. At a normal ~11 kt taxi that's a few minutes before the roll. The takeoff push then replaces it. It is tuned on the live 25R queue (eastbound ~100 m north of 25R). A plane stopped mid-taxiway or taxiing west after landing doesn't count. Set it up in `predeparture` in `config.json`: `runways` and `max_from_end_m`, or `"enabled": false`.

Landing alerts fire on the extended centreline, up to about 6 nm out, so you get a couple of minutes' warning. A runway decided more than 3 km out is marked "(likely)", because the parallel corridors overlap that far out. Alerts name the side of the airport, not the exact runway: **24s (north)** or **25s (south)**, or 6s / 7s in east flow. Inbound and approach alerts say "24s or 25s, too early to tell" until the plane lines up on one side's extended centreline, usually 10–15 nm out. They also give a rough ETA to touchdown, or to takeoff for the 25s heads-up. ADS-B doesn't carry the ATC runway assignment, so these are estimates. The exact runway is still logged as `runway_exact`. Each aircraft alerts once per movement: `cooldown_min` (20 min) per aircraft and alert kind, and `vip_inbound_cooldown_h` (4 h) for VIP inbound. The dedupe survives restarts.

### How Air Force One shows up

The VC-25A usually broadcasts ADS-B with its real hex, but it can also appear only as Mode S, with no position or an MLAT position. Flight-tracking sites that filter military traffic never show it. adsb.fi does not filter, so the spotter looks for it three ways:

1. a radius poll around LAX, every 8 s;
2. `/v2/hex/<watchlist>` every 20 s, which also returns records with no position;
3. adsb.fi's `/v2/mil` list every 60 s, filtered to Southern California.

For records with no position, it uses `lastPosition` or the rough receiver position.

## Takeoff push timed to the fly-by (added 2026-12-04)

The takeoff push is held so it arrives as the plane passes the apartment, its noise peak, instead of at the start of
the roll. The spotter first sees a takeoff on the ground roll (about 75 kt). The kitchen mics (Quake Node phone and the
Echo Show 8, quake-views' Noise tab) put the noise peak about 26 s after the lax-runways tracker logs a takeoff, and
the spotter saw KAL214 28 s before the tracker, so the push is held `takeoff_sync.delay_s` (45 s to start with) from
first sight, or `airborne_head_start_s` (20 s) less if the plane is first seen already climbing. The *about to depart*
heads-up and landing alerts are never held. A held push keeps its dedupe from the moment it's scheduled, records
`held_s` in sightings.jsonl, and is lost if the service restarts in those seconds.

**Calibration:** every takeoff the radius poll sees, special or not, on all four runways, is logged once to
`/mnt/usb1/lax-spotter/takeoff-detect.jsonl` (time, runway, altitude, speed). Averaging the kitchen mics' loudness
around those times gives the real delay per runway; set it in `config.json` → `takeoff_sync.delay_s`, e.g.
`{"25R": 44, "25L": 46, "24L": 60, "default": 45}`. Config edits are picked up within a minute, no restart needed.

## The push

The push goes to `notify.mobile_app_matts_iphone` as *time-sensitive* for VIP, emergency and runway alerts. Tapping it opens globe.adsb.fi, and there is a FlightAware button. A `tag` per aircraft makes the approach and landing pushes replace each other.

Each alert also:
- fires the HA event `lax_spotter_sighting`, which you can use in automations;
- sets `sensor.lax_spotter_latest`, with the full record as attributes; the sensor is set over REST, and the service re-posts it on start;
- appends to `/mnt/usb1/lax-spotter/sightings.jsonl`.

`/mnt/usb1/lax-spotter/status.json` shows the last poll.

## Editing the list

To edit the list, change `config.json` in the repo and deploy it (below). On the Pi you can also edit `~/lax-spotter/config.json` directly: the service rereads it every minute, with no restart needed.

- To add a tail, put its hex (lowercase) in `vip.hex` or its registration in `vip.reg`.
- To silence a noisy type, add it to `military.ignore_types`.
- To add a rare type, add its ICAO designator to `rare_types`.
- To change who gets the push, edit `notify`, a list of `notify.*` service names.

## Install / update

From the repo root on the PC:

```
tar cf - lax-spotter | ssh matt@192.168.4.98 'tar xf - && sh ~/lax-spotter/install.sh'
```

Test push:

```
ssh matt@192.168.4.98 'cd ~/lax-spotter && sudo python3 lax_spotter.py --test-notify'
```

Offline checks, no HA calls:

```
python3 test_spotter.py
```

These cover classification on all eight runway ends, VIP matching including a hidden-position VC-25A, a real C-32A record, today's C-17 practice approach, rollout-vs-takeoff, and dedupe.

## Feeds and limits

- **adsb.fi open data** allows about 1 request/s. This service makes about 0.2 requests/s, on the same IP as `lax-runways`.
- **adsb.lol** is used only when adsb.fi fails, for the radius poll only, at no more than one request every 30 s and 150 a day. It allows 500 a day without a key, and that budget is shared with `lax-runways`.
- **HA token:** the service reads it via systemd `LoadCredential=` from the root-only `/etc/kitchen-ha/api_token`, and never logs it.
