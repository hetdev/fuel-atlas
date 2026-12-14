"""Download OpenStreetMap fuel nodes and building centroids via ArcGIS."""

from datetime import UTC, datetime
from itertools import batched

import requests

BASE = "https://services6.arcgis.com/Do88DoK2xjTUCXd1/arcgis/rest/services"
FIELDS = ("addr_city", "addr_state", "addr_country", "brand", "operator", "name", "ref")
OUTPUT = {
    "outFields": ",".join(("OBJECTID", "osm_id2", *FIELDS)),
    "outSR": 4326,
    "f": "json",
}


def query(session, url, **params):
    # The list of object IDs can exceed the URL length limit.
    kwargs = {"data": params} if "objectIds" in params else {"params": params}
    response = session.request(
        "POST" if "data" in kwargs else "GET", url, timeout=(10, 100), **kwargs
    )
    response.raise_for_status()
    page = response.json()
    if "error" in page:
        raise ValueError(page["error"].get("message", "ArcGIS query failed"))
    return page


def element(feature, kind):
    attrs = feature["attributes"]
    geo = feature["geometry" if kind == "node" else "centroid"]
    identifier = int(attrs["osm_id2"])
    if identifier < 0:
        kind, identifier = "relation", -identifier
    return {
        "id": identifier,
        "type": kind,
        "lon": round(geo["x"], 7),
        "lat": round(geo["y"], 7),
        "tags": {
            "amenity": "fuel",
            **{k.replace("addr_", "addr:"): attrs[k] for k in FIELDS if attrs.get(k)},
        },
    }


def fuel_nodes(session):
    url = f"{BASE}/OSM_NA_Amenities/FeatureServer/0/query"
    last_id = 0
    while True:
        page = query(
            session,
            url,
            where=f"amenity='fuel' AND OBJECTID>{last_id}",
            orderByFields="OBJECTID ASC",
            resultType="standard",
            resultRecordCount=10000,
            **OUTPUT,
        )
        features = page["features"]
        for feature in features:
            yield element(feature, "node")
        if not page.get("exceededTransferLimit"):
            return
        if not features or features[-1]["attributes"]["OBJECTID"] <= last_id:
            raise ValueError("Incomplete OSM feature page")
        last_id = features[-1]["attributes"]["OBJECTID"]


def fuel_buildings(session):
    # Filter the large building layer once, then request only the matching records.
    url = f"{BASE}/OSM_NA_Buildings/FeatureServer/0/query"
    ids = query(session, url, where="amenity='fuel'", returnIdsOnly="true", f="json")[
        "objectIds"
    ]
    if not ids:
        raise ValueError("Empty fuel building list")
    for batch in batched(ids, 2000):
        page = query(
            session,
            url,
            objectIds=",".join(map(str, batch)),
            returnGeometry="false",
            returnCentroid="true",
            **OUTPUT,
        )
        if {f["attributes"]["OBJECTID"] for f in page["features"]} != set(batch):
            raise ValueError("Incomplete OSM building page")
        for feature in page["features"]:
            yield element(feature, "way")


def download_fuel():
    with requests.Session() as session:
        session.headers.update(
            {"User-Agent": "FuelAtlas/1.0 (https://github.com/hetdev/fuel-atlas)"}
        )
        elements = list(fuel_nodes(session))
        elements.extend(fuel_buildings(session))
    return {
        "downloaded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "elements": elements,
    }
