# Somalia SWALIM utilities

This repository now contains a helper script for downloading the "Level" value
associated with station **SH001** from the [SNRFA stations map](https://snrfa.faoswalim.org/stations/).

## Prerequisites

* Python 3.9+
* `requests` (`pip install requests`)

## Fetching the daily Level reading

```bash
python scripts/fetch_sh001_level.py
```

The command prints a JSON document similar to:

```json
{
  "attributes": { "Level": 2.45, "Station_ID": "SH001", "Date": 1700674800000 },
  "layer_url": "https://services7.arcgis.com/.../FeatureServer/0",
  "level": 2.45,
  "level_field": "Level",
  "station": "SH001"
}
```

The script:

1. Downloads the Experience Builder configuration from `https://snrfa.faoswalim.org/stations/config.json`.
2. Discovers the ArcGIS FeatureLayer URLs referenced by the application.
3. Searches for the record whose station code matches `SH001`.
4. Extracts the attribute whose name contains `Level` and reports it together with the
   timestamp (if present) and the raw attribute payload.

### Additional CLI options

* `--station` – query a different station code.
* `--config-url` – override the Experience Builder configuration location if the
  application is redeployed elsewhere.
* `--output` – write the JSON payload to a file instead of `stdout`.
* `--log-level` – emit debug information while troubleshooting, e.g. `--log-level DEBUG`.

### Automating daily collection

A simple cron entry can persist the readings every morning (runs at 06:00 UTC):

```
0 6 * * * /usr/bin/python3 /path/to/repo/scripts/fetch_sh001_level.py --output /path/to/logs/sh001_$(date +\%Y\%m\%d).json
```

Alternatively the script output can be piped into any data pipeline that expects JSON.
