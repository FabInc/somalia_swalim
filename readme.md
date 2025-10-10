# FSNAU River Levels Scraper

This repository provides a small, dependency light utility for downloading the
Somalia river level and flood risk information that is visualised on the
[FSNAU climate dashboard](https://dashboard.fsnau.org/climate/river_levels/).
The dashboard is backed by ArcGIS Online services.  The scraper automatically
locates the most recent feature service, downloads the historical records, and
normalises them into a tabular CSV file (plus an optional JSON dump that
contains the raw attributes).

## Installation

The scraper only relies on the Python standard library.  Creating a virtual
environment is still recommended so that the command line entry point can be
invoked without polluting your global Python installation:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt  # no-op placeholder
```

## Usage

Run the scraper from the repository root.  The example below collects all
available data starting from November 2019 and stores it in `data/river_levels.csv`
with an additional JSON dump.

```bash
python -m scraper.river_levels \
  --start 2019-11-01 \
  --output data/river_levels.csv \
  --json-output data/river_levels.json
```

The command attempts to discover the ArcGIS feature layer automatically.  If the
search ever fails (for example because FSNAU republishes the layer under a new
name) you can supply the item id or the full layer URL explicitly:

```bash
python -m scraper.river_levels --item-id <arcgis-item-id>
python -m scraper.river_levels --layer-url https://services7.arcgis.com/.../FeatureServer/0
```

The CSV file contains four columns: `date`, `district`, `level`, and
`colour`.  The JSON dump mirrors the CSV rows but also embeds the raw attribute
payload for troubleshooting.

## Development

Run the tests with `pytest` (the only optional development dependency):

```bash
pip install pytest
pytest
```

The codebase intentionally keeps external dependencies to a minimum so that the
scraper can run in constrained environments.
