"""Resolve free-text US locations with Photon, using the local catalog first."""

import re
from hashlib import sha256
from math import isfinite

import requests
from django.conf import settings
from django.core import signing
from django.core.cache import cache

from .catalog import Place, resolve

SELECTION_SALT = "planner.place"
US_REGIONS = frozenset(
    [
        "AK",
        "AL",
        "AR",
        "AZ",
        "CA",
        "CO",
        "CT",
        "DC",
        "DE",
        "FL",
        "GA",
        "HI",
        "IA",
        "ID",
        "IL",
        "IN",
        "KS",
        "KY",
        "LA",
        "MA",
        "MD",
        "ME",
        "MI",
        "MN",
        "MO",
        "MS",
        "MT",
        "NC",
        "ND",
        "NE",
        "NH",
        "NJ",
        "NM",
        "NV",
        "NY",
        "OH",
        "OK",
        "OR",
        "PA",
        "RI",
        "SC",
        "SD",
        "TN",
        "TX",
        "UT",
        "VA",
        "VT",
        "WA",
        "WI",
        "WV",
        "WY",
        "US",
    ]
)


class GeocodingError(Exception):
    pass


def us_qualifier(query):
    """True when the query ends with a US state code or a ZIP code."""
    match = re.search(
        r",\s*(?:(\d{5})(?:-\d{4})?|([a-z]{2})(?:\s+\d{5}(?:-\d{4})?)?)$",
        query,
        re.IGNORECASE,
    )
    return bool(match) and (bool(match[1]) or match[2].upper() in US_REGIONS)


def suggest(query):
    local = resolve(query)
    if local:
        return [local]
    region = re.search(r",\s*([a-z]{2})(?:\s+\d{5}(?:-\d{4})?)?$", query, re.IGNORECASE)
    if region and region[1].upper() not in US_REGIONS:
        return []

    key = "photon:" + sha256(query.casefold().encode()).hexdigest()
    cached = cache.get(key)
    if cached is not None:
        return cached

    # "Toronto, Ontario" names a place abroad. Without a US state or ZIP at the end,
    # search without the country filter so the best match can reveal it.
    params = {"q": query, "limit": 6, "lang": "en"}
    if "," not in query or us_qualifier(query):
        params["countrycode"] = "US"
    try:
        response = requests.get(
            f"{settings.PHOTON_URL}/api/",
            params=params,
            headers={
                "User-Agent": "FuelAtlas/1.0 (https://github.com/hetdev/fuel-atlas)"
            },
            timeout=(2, 4),
        )
        response.raise_for_status()
        features = response.json()["features"]
        if not isinstance(features, list):
            raise TypeError("Invalid Photon response")
    except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
        raise GeocodingError from exc

    places = []
    for index, feature in enumerate(features):
        try:
            props = feature["properties"]
            country = props.get("countrycode", "").upper()
            # A foreign best match shows that the qualifier named another country.
            if not index and "countrycode" not in params and country not in ("", "US"):
                break
            if country != "US":
                continue
            lon, lat = map(float, feature["geometry"]["coordinates"])
            if not (
                isfinite(lon) and isfinite(lat) and abs(lon) <= 180 and abs(lat) <= 90
            ):
                continue
            street = " ".join(
                filter(None, (props.get("housenumber"), props.get("street")))
            )
            name = props.get("name") or street
            category = props.get("osm_value")
            if props.get("name") and category in {
                "station",
                "stop",
                "platform",
                "bus_stop",
            }:
                name += f" ({category.replace('_', ' ')})"
            label = ", ".join(
                dict.fromkeys(
                    filter(
                        None,
                        (
                            name,
                            street,
                            props.get("city"),
                            props.get("state"),
                            props.get("postcode"),
                        ),
                    )
                )
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if label and len(label) <= 240:
            place = Place(label, (lon, lat))
            if place not in places:
                places.append(place)

    cache.set(key, places, timeout=3600 if places else 300)
    return places


def sign_place(place):
    return signing.dumps([place.label, *place.point], salt=SELECTION_SALT)


def selected_place(token, label):
    signed_label, lon, lat = signing.loads(token, salt=SELECTION_SALT)
    if signed_label != label:
        raise signing.BadSignature("Place label changed")
    return Place(signed_label, (lon, lat))
