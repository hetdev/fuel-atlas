"""Enrich missing station coordinates from one cached OpenStreetMap extract."""

import csv
import json
from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from planner.osm import FuelIndex
from planner.osm_source import download_fuel

FIELDS = ("opis_id", "longitude", "latitude", "match", "osm_id", "osm_date")


@contextmanager
def atomic_file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        yield temporary
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def save_csv(path, fields, rows):
    with (
        atomic_file(path) as temporary,
        temporary.open("w", newline="", encoding="utf-8") as file,
    ):
        writer = csv.DictWriter(file, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def load_extract(path, download):
    body = download_fuel() if download else json.loads(path.read_bytes())
    if not isinstance(body, dict) or body.get("remark") or not body.get("elements"):
        raise CommandError("Incomplete OSM response. Check the extract or retry later.")
    index = FuelIndex(body["elements"])
    if not index.by_name:
        raise CommandError("The extract contained no usable US fuel stations.")
    if download:
        with atomic_file(path) as temporary:
            temporary.write_text(json.dumps(body, separators=(",", ":")))
    return index, body.get("downloaded_at") or body.get("osm3s", {}).get(
        "timestamp_osm_base", ""
    )


class Command(BaseCommand):
    help = "Find missing US truck stops using OpenStreetMap and audit every CSV identifier."

    def add_arguments(self, parser):
        source = parser.add_mutually_exclusive_group()
        source.add_argument(
            "--input",
            type=Path,
            help="Use a local Overpass JSON export, without network access.",
        )
        source.add_argument(
            "--refresh", action="store_true", help="Refresh the cached OSM extract."
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Write the audit only, leaving planner coordinates unchanged.",
        )
        parser.add_argument(
            "--report",
            type=Path,
            help="Audit CSV path (default: reports/station-coverage.csv).",
        )

    def handle(self, *args, **options):
        root = settings.BASE_DIR
        data = root / "data"
        target = data / "osm-stores.csv"
        source = options["input"] or data / ".cache/osm-fuel.json"
        report = options["report"] or root / "reports/station-coverage.csv"
        prices = root / "fuel-prices-for-be-assessment.csv"
        if report.resolve() in {
            p.resolve() for p in (source, prices, target, data / "stores.csv")
        }:
            raise CommandError("Choose a report path separate from the source files.")
        download = not options["input"] and (options["refresh"] or not source.exists())
        self.stdout.write(
            "Downloading OSM fuel stations..." if download else f"Reading {source}"
        )
        try:
            index, date = load_extract(source, download)
        except (
            requests.RequestException,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            raise CommandError(f"Cannot load OSM fuel stations: {exc}") from exc

        with prices.open(encoding="utf-8-sig") as file:
            groups = defaultdict(list)
            for row in csv.DictReader(file):
                groups[row["OPIS Truckstop ID"]].append(row)
        with (data / "stores.csv").open() as file:
            known = {r["opis_id"]: r for r in csv.DictReader(file)}
        saved = {}
        if target.exists():
            with target.open() as file:
                saved = {
                    r["opis_id"]: r
                    for r in csv.DictReader(file)
                    if r["opis_id"] not in known
                }

        audit, additions = [], {}
        claimed = {r["osm_id"] for r in saved.values()}
        for opis_id, rows in groups.items():
            first = rows[0]
            record = known.get(opis_id) or saved.get(opis_id)
            item = {
                "opis_id": opis_id,
                "price_rows": len(rows),
                "name": first["Truckstop Name"].strip(),
                "city": first["City"].strip(),
                "state": first["State"],
            }
            audit.append(item)
            if record:
                item.update(record)
                continue
            if item["state"] not in index.states:
                item["match"] = "outside_us"
                continue
            method, candidates = index.match(rows)
            item["match"] = method
            item["osm_id"] = "|".join(c.osm_id for c in candidates)
            if len(candidates) == 1:
                additions[opis_id] = (item, candidates[0])

        # A single OSM object cannot resolve two distinct OPIS IDs by guesswork.
        counts = Counter(point.osm_id for _, point in additions.values())
        new = 0
        for opis_id, (item, point) in additions.items():
            if counts[point.osm_id] > 1 or point.osm_id in claimed:
                item["match"] = "conflict"
                continue
            item.update(
                longitude=point.point[0], latitude=point.point[1], osm_date=date
            )
            saved[opis_id] = {field: item[field] for field in FIELDS}
            new += 1
        save_csv(report, (*FIELDS, "name", "city", "state", "price_rows"), audit)
        if not options["dry_run"]:
            save_csv(target, FIELDS, (saved[k] for k in sorted(saved, key=int)))
        self.stdout.write(
            f"{len(groups)} OPIS IDs, {new} new matches. Report: {report}"
        )
        for name, count in sorted(Counter(row["match"] for row in audit).items()):
            self.stdout.write(f"{name}: {count}")
        if options["dry_run"]:
            self.stdout.write("Dry run. Planner coordinates unchanged.")
        elif new:
            self.stdout.write(
                "Restart the Django server to reload the station catalog."
            )
