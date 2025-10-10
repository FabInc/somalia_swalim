import datetime as dt

import pytest

from scraper.river_levels import (
    ArcGISLayer,
    ArcGISRiverLevelsClient,
    COLOUR_FIELD_CANDIDATES,
    DISTRICT_FIELD_CANDIDATES,
    VALUE_FIELD_CANDIDATES,
)


def make_client():
    return ArcGISRiverLevelsClient()


def test_extract_first_match_prefers_exact_key():
    client = make_client()
    attrs = {"district": "Belet Weyne", "district_name": "Backup"}
    value = client._extract_first_match(attrs, DISTRICT_FIELD_CANDIDATES)
    assert value == "Belet Weyne"


def test_extract_first_match_supports_fuzzy_lookup():
    client = make_client()
    attrs = {"District_Name": "Jowhar"}
    value = client._extract_first_match(attrs, DISTRICT_FIELD_CANDIDATES)
    assert value == "Jowhar"


def test_coerce_to_date_supports_milliseconds():
    client = make_client()
    expected = dt.date(2024, 12, 28)
    milliseconds = int(dt.datetime(2024, 12, 28, 0, 0).timestamp() * 1000)
    actual = client._coerce_to_date(milliseconds)
    assert actual == expected


def test_normalise_feature_builds_record():
    client = make_client()
    layer = ArcGISLayer(url="https://example.com", date_field="report_date", metadata={})
    milliseconds = int(dt.datetime(2024, 10, 2, 0, 0).timestamp() * 1000)
    feature = {
        "attributes": {
            "report_date": milliseconds,
            "district_name": "Bu'aale",
            "river_level": "Bank full",
            "indicator_color": "#ff0000",
        }
    }
    record = client.normalise_feature(feature, layer)
    assert record.date == dt.date(2024, 10, 2)
    assert record.district == "Bu'aale"
    assert record.level == "Bank full"
    assert record.colour == "#ff0000"


@pytest.mark.parametrize(
    "field_candidates",
    [DISTRICT_FIELD_CANDIDATES, VALUE_FIELD_CANDIDATES, COLOUR_FIELD_CANDIDATES],
)
def test_extract_first_match_returns_none_for_missing_field(field_candidates):
    client = make_client()
    assert client._extract_first_match({}, field_candidates) is None
