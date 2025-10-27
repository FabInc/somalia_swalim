#!/usr/bin/env python3
"""Fetch the latest "Level" reading for station SH001 from the SNRFA portal.

The script discovers the ArcGIS FeatureLayer used by the public map and queries it
for the attribute that stores the water *Level* value displayed in the UI.  It
tries to stay resilient to minor schema changes so it can keep running as long
as the portal continues to expose the data layer.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import sys
from dataclasses import dataclass
from typing import Iterable, List, Optional

import requests

LOGGER = logging.getLogger(__name__)
DEFAULT_CONFIG_URL = "https://snrfa.faoswalim.org/stations/config.json"
STATION_CODE = "SH001"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


class FetchError(RuntimeError):
    """Raised when the remote service cannot be contacted or parsed."""


@dataclass
class LevelReading:
    station_code: str
    level_field: str
    level_value: float | str | None
    layer_url: str
    observed_at: Optional[dt.datetime]
    raw_feature: dict

    def as_dict(self) -> dict:
        """Return the reading as a JSON-serialisable structure."""
        payload = {
            "station": self.station_code,
            "layer_url": self.layer_url,
            "level_field": self.level_field,
            "level": self.level_value,
        }
        if self.observed_at is not None:
            payload["observed_at"] = self.observed_at.isoformat()
        payload["attributes"] = self.raw_feature.get("attributes", {})
        return payload


class ArcGISFeatureLayer:
    """Minimal ArcGIS FeatureLayer client."""

    def __init__(self, url: str, session: Optional[requests.Session] = None) -> None:
        self.url = url.rstrip("/")
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", USER_AGENT)

    def describe(self) -> dict:
        response = self.session.get(self.url, params={"f": "json"}, timeout=30)
        if response.status_code != 200:
            raise FetchError(
                f"Failed to describe feature layer {self.url}: "
                f"HTTP {response.status_code}"
            )
        data = response.json()
        if "fields" not in data:
            raise FetchError(f"Unexpected feature layer description for {self.url}")
        return data

    def query(self, **params) -> dict:
        request_params = {
            "f": "json",
            "returnGeometry": "false",
            "outFields": "*",
        }
        request_params.update(params)
        response = self.session.get(f"{self.url}/query", params=request_params, timeout=30)
        if response.status_code != 200:
            raise FetchError(
                f"Failed to query feature layer {self.url}: HTTP {response.status_code}"
            )
        data = response.json()
        if "features" not in data:
            raise FetchError(f"Unexpected query response for {self.url}")
        return data


def fetch_json(url: str, session: Optional[requests.Session] = None) -> dict:
    session = session or requests.Session()
    session.headers.setdefault("User-Agent", USER_AGENT)
    response = session.get(url, timeout=30)
    if response.status_code != 200:
        raise FetchError(f"Failed to fetch {url}: HTTP {response.status_code}")
    try:
        return response.json()
    except json.JSONDecodeError as exc:  # pragma: no cover - defensive guard
        raise FetchError(f"Unable to parse JSON from {url}") from exc


def discover_feature_layers(config: dict) -> List[str]:
    """Extract potential FeatureLayer URLs from an Experience Builder config."""

    urls: List[str] = []

    def _scan(value: object) -> None:
        if isinstance(value, dict):
            url = value.get("url") if isinstance(value.get("url"), str) else None
            if url and "FeatureServer" in url:
                trimmed = url.rstrip("/")
                if trimmed not in urls:
                    urls.append(trimmed)
            for nested in value.values():
                _scan(nested)
        elif isinstance(value, list):
            for item in value:
                _scan(item)

    _scan(config)
    return urls


def choose_station_field(fields: Iterable[dict]) -> List[str]:
    """Return candidate attribute names that may store the station code."""

    candidates: List[str] = []
    fallbacks: List[str] = []
    for field in fields:
        if field.get("type") != "esriFieldTypeString":
            continue
        name = field.get("name", "")
        lname = name.lower()
        if not name:
            continue
        if "station" in lname and ("code" in lname or "id" in lname):
            candidates.append(name)
        elif "code" in lname:
            fallbacks.append(name)
    return candidates + fallbacks


def first_level_field(attributes: dict) -> Optional[str]:
    for key, value in attributes.items():
        if key and isinstance(key, str) and "level" in key.lower():
            if value not in (None, ""):
                return key
    return None


def extract_datetime(attributes: dict) -> Optional[dt.datetime]:
    for key, value in attributes.items():
        if not key:
            continue
        lname = key.lower()
        if "date" in lname or "time" in lname:
            if isinstance(value, (int, float)):
                # ArcGIS stores dates as milliseconds since epoch
                try:
                    return dt.datetime.utcfromtimestamp(value / 1000.0).replace(tzinfo=dt.timezone.utc)
                except (OverflowError, ValueError):
                    continue
            if isinstance(value, str):
                for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M"):
                    try:
                        return dt.datetime.strptime(value, fmt)
                    except ValueError:
                        continue
    return None


def find_station_level(config_url: str, station_code: str) -> LevelReading:
    session = requests.Session()
    config = fetch_json(config_url, session=session)
    layer_urls = discover_feature_layers(config)
    if not layer_urls:
        raise FetchError("No FeatureLayer URLs discovered in the Experience Builder config")

    station_code = station_code.upper()

    for url in layer_urls:
        layer = ArcGISFeatureLayer(url, session=session)
        description = layer.describe()
        candidates = choose_station_field(description.get("fields", []))
        if not candidates:
            continue
        for field in candidates:
            where = f"UPPER({field})='{station_code}'"
            LOGGER.debug("Querying %s with %s", url, where)
            result = layer.query(where=where)
            features = result.get("features", [])
            if not features:
                continue
            feature = features[0]
            attributes = feature.get("attributes", {})
            level_field = first_level_field(attributes)
            if not level_field:
                continue
            observed_at = extract_datetime(attributes)
            value = attributes.get(level_field)
            LOGGER.info(
                "Found level value %.2f in %s (%s)",
                value if isinstance(value, (int, float)) else float("nan"),
                url,
                level_field,
            )
            return LevelReading(
                station_code=station_code,
                level_field=level_field,
                level_value=value,
                layer_url=url,
                observed_at=observed_at,
                raw_feature=feature,
            )
    raise FetchError(
        f"Unable to locate station {station_code} in any discovered FeatureLayer"
    )


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config-url",
        default=DEFAULT_CONFIG_URL,
        help="Experience Builder configuration URL to inspect",
    )
    parser.add_argument(
        "--station",
        default=STATION_CODE,
        help="Station code to query (default: %(default)s)",
    )
    parser.add_argument(
        "--output",
        type=str,
        help="Optional file path to write the reading as JSON",
    )
    parser.add_argument(
        "--log-level",
        default="WARNING",
        help="Python logging level (default: %(default)s)",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)s: %(message)s")

    try:
        reading = find_station_level(args.config_url, args.station)
    except FetchError as exc:
        LOGGER.error("%s", exc)
        return 1

    output = reading.as_dict()
    payload = json.dumps(output, indent=2, sort_keys=True)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as file_obj:
            file_obj.write(payload)
    else:
        print(payload)
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entrypoint
    sys.exit(main())
