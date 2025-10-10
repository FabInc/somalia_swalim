"""High level helpers for collecting river level data from the FSNAU dashboard.

The public FSNAU dashboard that exposes the river level information is built on
ArcGIS Online feature services.  Accessing the dashboard from code therefore
reduces to locating the appropriate ArcGIS layer and querying it.

This module contains utilities that automate three tasks:

* discovering the ArcGIS layer used by the dashboard
* downloading all features within a temporal extent
* normalising the attributes into a consistent schema that contains the date,
  the administrative unit (district) and the qualitative indicator that also
  drives the colour coding used by the dashboard

The implementation intentionally avoids hard coding a single service URL.  The
FSNAU team occasionally republishes their layers which changes the underlying
ArcGIS item identifier.  To make the scraper resilient the discovery logic
performs a search against ArcGIS Online and falls back to user supplied
information when discovery fails.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Sequence

LOGGER = logging.getLogger(__name__)


ARC_GIS_SEARCH_URL = "https://www.arcgis.com/sharing/rest/search"
ARC_GIS_ITEM_URL = "https://www.arcgis.com/sharing/rest/content/items/{item_id}"
DEFAULT_SEARCH_QUERY = (
    "(river level OR flood) site:dashboard.fsnau.org (Feature Service)"
)

# Field heuristics ---------------------------------------------------------

DISTRICT_FIELD_CANDIDATES = [
    "district",
    "district_name",
    "districtname",
    "district_n",
    "dist_name",
    "distric",
    "name",
    "location",
    "station",
    "gauge",
]

VALUE_FIELD_CANDIDATES = [
    "level",
    "river_level",
    "status",
    "stage",
    "value",
    "indicator",
    "gauge_reading",
]

COLOUR_FIELD_CANDIDATES = [
    "colour",
    "color",
    "box_colour",
    "box_color",
    "indicator_colour",
    "indicator_color",
    "fill",
    "hex",
]

DATE_FIELD_CANDIDATES = [
    "date",
    "observation_date",
    "report_date",
    "created_date",
    "modified_date",
    "datetime",
]


@dataclass
class ArcGISLayer:
    """Representation of an ArcGIS feature layer."""

    url: str
    date_field: Optional[str]
    metadata: Dict[str, object]


@dataclass
class RiverLevelRecord:
    """Normalised representation of a single river level reading."""

    date: Optional[dt.date]
    district: Optional[str]
    level: Optional[str]
    colour: Optional[str]
    raw: Dict[str, object]

    def as_dict(self) -> Dict[str, object]:
        result: Dict[str, object] = {
            "date": self.date.isoformat() if isinstance(self.date, dt.date) else None,
            "district": self.district,
            "level": self.level,
            "colour": self.colour,
        }
        result["raw"] = self.raw
        return result


class HttpClient:
    """Very small helper around :mod:`urllib` that adds retries."""

    def __init__(self, retries: int = 3, backoff: float = 0.3, timeout: float = 30.0) -> None:
        self.retries = retries
        self.backoff = backoff
        self.timeout = timeout

    def get_json(self, url: str, *, params: Optional[Dict[str, object]] = None) -> Dict[str, object]:
        query = ""
        if params:
            encoded_params = urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None}
            )
            query = f"?{encoded_params}"
        request_url = f"{url}{query}"
        last_error: Optional[Exception] = None
        for attempt in range(self.retries + 1):
            try:
                LOGGER.debug("GET %s", request_url)
                with urllib.request.urlopen(request_url, timeout=self.timeout) as response:
                    data = response.read()
                    return json.loads(data.decode("utf-8"))
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as error:
                last_error = error
                if attempt == self.retries:
                    break
                sleep_for = self.backoff * (2**attempt)
                LOGGER.warning(
                    "Request to %s failed (%s). Retrying in %.1fs", request_url, error, sleep_for
                )
                time.sleep(sleep_for)
        if last_error:
            raise last_error
        raise RuntimeError(f"Failed to fetch '{request_url}'")


class ArcGISRiverLevelsClient:
    """Small helper client that wraps ArcGIS REST endpoints."""

    def __init__(
        self,
        *,
        http_client: Optional[HttpClient] = None,
    ) -> None:
        self.http = http_client or HttpClient()

    # -- HTTP helpers -----------------------------------------------------

    def _get_json(self, url: str, *, params: Optional[Dict[str, object]] = None) -> Dict[str, object]:
        return self.http.get_json(url, params=params)

    # -- Discovery --------------------------------------------------------

    def discover_layer(
        self,
        *,
        item_id: Optional[str] = None,
        layer_url: Optional[str] = None,
        layer_index: int = 0,
        search_query: str = DEFAULT_SEARCH_QUERY,
    ) -> ArcGISLayer:
        """Discover and describe the ArcGIS layer that stores the data."""

        if layer_url:
            LOGGER.info("Using explicit layer URL: %s", layer_url)
            return self._load_layer(layer_url)

        if item_id is None:
            LOGGER.info(
                "Searching ArcGIS Online for river level layer using query '%s'",
                search_query,
            )
            item_id, item_url = self._search_for_feature_service(search_query)
        else:
            LOGGER.info("Using provided ArcGIS item id %s", item_id)
            item_url = None

        if not item_id:
            raise RuntimeError("Failed to discover a suitable ArcGIS feature layer")

        if not item_url:
            item_details = self._get_json(
                ARC_GIS_ITEM_URL.format(item_id=item_id),
                params={"f": "json"},
            )
            item_url = item_details.get("url")
            if not item_url:
                raise RuntimeError(
                    f"ArcGIS item '{item_id}' does not expose a feature layer URL"
                )

        layer_url = item_url.rstrip("/")
        if not layer_url.split("/")[-1].isdigit():
            layer_url = f"{layer_url}/{layer_index}"

        LOGGER.info("Resolved layer URL: %s", layer_url)
        return self._load_layer(layer_url)

    def _search_for_feature_service(
        self, search_query: str
    ) -> (Optional[str], Optional[str]):
        params = {
            "f": "json",
            "q": search_query,
            "num": 20,
            "sortField": "modified",
            "sortOrder": "desc",
        }
        payload = self._get_json(ARC_GIS_SEARCH_URL, params=params)
        for result in payload.get("results", []):
            if "Feature Service" not in result.get("type", ""):
                continue
            title = result.get("title", "").lower()
            if "river" not in title and "flood" not in title:
                continue
            LOGGER.info(
                "Found candidate ArcGIS item: %s (%s)",
                result.get("title"),
                result.get("id"),
            )
            return result.get("id"), result.get("url")
        return None, None

    def _load_layer(self, layer_url: str) -> ArcGISLayer:
        layer_url = layer_url.rstrip("/")
        metadata = self._get_json(layer_url, params={"f": "json"})
        date_field = self._identify_date_field(metadata.get("fields", []))
        LOGGER.info("Identified date field '%s' on layer", date_field)
        return ArcGISLayer(url=layer_url, date_field=date_field, metadata=metadata)

    @staticmethod
    def _identify_date_field(
        fields: Sequence[Dict[str, object]]
    ) -> Optional[str]:
        for field in fields:
            field_type = str(field.get("type", "")).lower()
            name = str(field.get("name", ""))
            if "date" in field_type or field_type.endswith("date"):
                return name
        # fallback to heuristics based on the field name alone
        for field_name in DATE_FIELD_CANDIDATES:
            for field in fields:
                if field_name.lower() == str(field.get("name", "")).lower():
                    return str(field.get("name"))
        return None

    # -- Data fetching ----------------------------------------------------

    def iter_features(
        self,
        layer: ArcGISLayer,
        *,
        page_size: int = 2000,
        where: str = "1=1",
        out_fields: str = "*",
    ) -> Iterator[Dict[str, object]]:
        """Yield every feature from a layer, handling pagination transparently."""

        offset = 0
        while True:
            params = {
                "f": "json",
                "where": where,
                "outFields": out_fields,
                "orderByFields": layer.date_field or "OBJECTID",
                "resultOffset": offset,
                "resultRecordCount": page_size,
                "returnGeometry": False,
            }
            payload = self._get_json(f"{layer.url}/query", params=params)
            features = payload.get("features", [])
            LOGGER.debug("Fetched %s features (offset=%s)", len(features), offset)
            for feature in features:
                yield feature
            if not payload.get("exceededTransferLimit") and (
                not features or len(features) < page_size
            ):
                break
            offset += page_size

    # -- Normalisation ----------------------------------------------------

    def normalise_feature(
        self, feature: Dict[str, object], layer: ArcGISLayer
    ) -> RiverLevelRecord:
        attributes = feature.get("attributes", feature)
        if not isinstance(attributes, dict):
            attributes = {}
        date_value = self._extract_date(attributes, layer.date_field)
        district = self._extract_first_match(attributes, DISTRICT_FIELD_CANDIDATES)
        level = self._extract_first_match(attributes, VALUE_FIELD_CANDIDATES)
        colour = self._extract_first_match(attributes, COLOUR_FIELD_CANDIDATES)
        return RiverLevelRecord(
            date=date_value,
            district=district,
            level=level,
            colour=colour,
            raw=attributes,
        )

    def _extract_date(
        self, attributes: Dict[str, object], date_field: Optional[str]
    ) -> Optional[dt.date]:
        candidates: List[object] = []
        if date_field and date_field in attributes:
            candidates.append(attributes[date_field])
        for field in DATE_FIELD_CANDIDATES:
            if field in attributes and attributes[field] not in candidates:
                candidates.append(attributes[field])
        for value in candidates:
            parsed = self._coerce_to_date(value)
            if parsed is not None:
                return parsed
        return None

    @staticmethod
    def _coerce_to_date(value: object) -> Optional[dt.date]:
        if value is None:
            return None
        if isinstance(value, dt.date):
            return value
        if isinstance(value, (int, float)):
            try:
                milliseconds = int(value)
            except (TypeError, ValueError):
                return None
            try:
                return dt.datetime.fromtimestamp(
                    milliseconds / 1000, tz=dt.timezone.utc
                ).date()
            except (OverflowError, OSError, ValueError):
                return None
        if isinstance(value, str) and value.strip():
            text = value.strip()
            for fmt in (
                "%Y-%m-%d",
                "%d-%m-%Y",
                "%d/%m/%Y",
                "%Y/%m/%d",
                "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%dT%H:%M:%S.%f",
            ):
                try:
                    return dt.datetime.strptime(text, fmt).date()
                except ValueError:
                    continue
        return None

    @staticmethod
    def _extract_first_match(
        attributes: Dict[str, object], candidates: Sequence[str]
    ) -> Optional[str]:
        lowered = {k.lower(): v for k, v in attributes.items() if isinstance(k, str)}
        for candidate in candidates:
            key = candidate.lower()
            if key in lowered:
                value = lowered[key]
                if value is None:
                    return None
                return str(value)
        # allow fuzzy matching when the schema differs slightly
        for key, value in lowered.items():
            for candidate in candidates:
                if candidate.lower() in key:
                    if value is None:
                        return None
                    return str(value)
        return None

    # -- Public helpers ---------------------------------------------------

    def fetch_records(
        self,
        *,
        start: Optional[dt.date] = None,
        end: Optional[dt.date] = None,
        item_id: Optional[str] = None,
        layer_url: Optional[str] = None,
        layer_index: int = 0,
        search_query: str = DEFAULT_SEARCH_QUERY,
    ) -> List[RiverLevelRecord]:
        """Download and normalise river level data."""

        layer = self.discover_layer(
            item_id=item_id,
            layer_url=layer_url,
            layer_index=layer_index,
            search_query=search_query,
        )

        records: List[RiverLevelRecord] = []
        for feature in self.iter_features(layer):
            record = self.normalise_feature(feature, layer)
            if start and (record.date is None or record.date < start):
                continue
            if end and (record.date is None or record.date > end):
                continue
            records.append(record)
        LOGGER.info("Fetched %s records after filtering", len(records))
        return records


# -- Command line interface -------------------------------------------------


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download FSNAU river level data"
    )
    parser.add_argument(
        "--start", type=str, default="2019-11-01", help="Start date (YYYY-MM-DD)"
    )
    parser.add_argument("--end", type=str, help="End date (YYYY-MM-DD)")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/river_levels.csv"),
        help="Output CSV file",
    )
    parser.add_argument(
        "--json-output",
        type=Path,
        help="Optional path to write the raw JSON dump",
    )
    parser.add_argument(
        "--item-id", type=str, help="ArcGIS item identifier of the feature layer"
    )
    parser.add_argument(
        "--layer-url",
        type=str,
        help="Explicit ArcGIS layer URL to bypass discovery",
    )
    parser.add_argument(
        "--layer-index",
        type=int,
        default=0,
        help="Layer index when an item contains multiple layers",
    )
    parser.add_argument(
        "--search-query",
        type=str,
        default=DEFAULT_SEARCH_QUERY,
        help="Custom ArcGIS search query",
    )
    parser.add_argument(
        "--log-level", type=str, default="INFO", help="Logging level (e.g. INFO, DEBUG)"
    )
    return parser


def parse_date(date_text: Optional[str]) -> Optional[dt.date]:
    if not date_text:
        return None
    try:
        return dt.datetime.strptime(date_text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise SystemExit(f"Invalid date '{date_text}' - expected YYYY-MM-DD") from exc


def write_csv(path: Path, records: Iterable[RiverLevelRecord]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["date", "district", "level", "colour"])
        for record in records:
            writer.writerow(
                [
                    record.date.isoformat() if record.date else None,
                    record.district,
                    record.level,
                    record.colour,
                ]
            )
    LOGGER.info("Wrote CSV dataset to %s", path)


def write_json(path: Path, records: Iterable[RiverLevelRecord]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialisable = [record.as_dict() for record in records]
    with path.open("w", encoding="utf-8") as handle:
        json.dump(serialisable, handle, ensure_ascii=False, indent=2)
    LOGGER.info("Wrote JSON dataset to %s", path)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO)
    )

    start = parse_date(args.start) if args.start else None
    end = parse_date(args.end) if args.end else None

    client = ArcGISRiverLevelsClient()
    records = client.fetch_records(
        start=start,
        end=end,
        item_id=args.item_id,
        layer_url=args.layer_url,
        layer_index=args.layer_index,
        search_query=args.search_query,
    )

    write_csv(args.output, records)
    if args.json_output:
        write_json(args.json_output, records)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
