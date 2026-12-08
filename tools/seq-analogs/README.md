# Aftershock sequence analogs

Scripts used to compare the Manhattan Beach M5.0 sequence (ci41581136, 2026-11-28) with other sequences.
Plain Python 3, standard library only.

- `seqmatch.py`: fingerprints every independent mainshock in four pools (US west/central and global M6.5+ from
  USGS ComCat, Italy from INGV, New Zealand from GeoNet) over its first 9.4 days. Writes `seqmatch.json`.
- `rank.py seqmatch.json`: ranks them by distance to ours (aftershock count, decay, biggest aftershock, late
  aftershocks, foreshocks).
- `after.py`: what happened after day 9.4 for the closest matches.
- `analogs.py`, `fs.py`: the earlier Southern California aftershock and foreshock comparisons.

USGS rate-limits (HTTP 429) after about 1,000 quick queries; keep to 4 threads and back off.
