"""Build an offline crosswalk from OPIS IDs to All The Places branches."""

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from urllib.request import urlretrieve

ROOT = Path(__file__).resolve().parents[1]
RUN = "2026-12-05-13-32-33"
SOURCE = f"https://alltheplaces-data.openaddresses.io/runs/{RUN}/output"
CHAINS = {
    "loves_us": ("LOVES",),
    "pilot_flying_j": ("PILOT", "FLYING J", "ONE9"),
    "kwik_trip": ("KWIK TRIP", "KWIK STAR"),
    "travelcenters_of_america_us": ("TA ", "TA-", "PETRO "),
    "circle_k": ("CIRCLE K",),
    "caseys_general_store_us": ("CASEYS",),
    "maverik": ("MAVERIK",),
    "quiktrip_us": ("QUIKTRIP",),
    "sheetz": ("SHEETZ",),
    "speedway_us": ("SPEEDWAY",),
    "thorntons_us": ("THORNTONS",),
    "allsups_yesway_us": ("ALLSUPS",),
}


def normalize(city):
    return re.sub("[^A-Z]", "", (city or "").upper().replace("SAINT ", "ST "))


def build(directory):
    by_number, by_city = defaultdict(set), defaultdict(set)
    for chain in CHAINS:
        path = directory / f"{chain}.geojson"
        if not path.exists():
            urlretrieve(f"{SOURCE}/{path.name}", path)
        for feature in json.loads(path.read_text())["features"]:
            props = feature["properties"]
            if props.get("addr:country") != "US" or not feature.get("geometry"):
                continue
            state = props.get("addr:state")
            city = normalize(props.get("addr:city"))
            point = tuple(round(x, 6) for x in feature["geometry"]["coordinates"][:2])
            if city:
                by_city[chain, state, city].add(point)
            ref = str(props.get("ref", "")).removesuffix("_fuel")
            if ref.isdigit():
                by_number[chain, state, int(ref)].add(point)

    stores = {}
    with (ROOT / "fuel-prices-for-be-assessment.csv").open() as file:
        for row in csv.DictReader(file):
            name = row["Truckstop Name"].upper().replace("'", "")
            chain = next(
                (c for c, prefixes in CHAINS.items() if name.startswith(prefixes)), None
            )
            if not chain:
                continue
            state, city = row["State"], normalize(row["City"])
            number = re.search(r"#\s*(\d+)", name)
            candidates = by_city[chain, state, city]
            method = "unique_city"
            if number and chain not in {"quiktrip_us", "allsups_yesway_us"}:
                candidates = by_number[chain, state, int(number[1])]
                method = "store_number"
            if len(candidates) == 1:
                opis_id = int(row["OPIS Truckstop ID"])
                if opis_id not in stores or method == "store_number":
                    stores[opis_id] = (*next(iter(candidates)), method)

    with (ROOT / "data/stores.csv").open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["opis_id", "longitude", "latitude", "match"])
        for key, value in sorted(stores.items()):
            writer.writerow([key, *value])
    print(f"{len(stores)} stores", Counter(v[2] for v in stores.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory", type=Path, help="Download cache for public GeoJSON files"
    )
    directory = parser.parse_args().directory
    directory.mkdir(parents=True, exist_ok=True)
    build(directory)
