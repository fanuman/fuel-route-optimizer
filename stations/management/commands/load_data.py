"""Load the prepared CSVs (committed in data/) into the database."""

import csv
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from stations.models import FuelStation, Place


class Command(BaseCommand):
    help = "Load data/stations_geocoded.csv and data/us_places.csv into the DB."

    def handle(self, *args, **opts):
        data = Path(settings.DATA_DIR)
        stations_csv = data / "stations_geocoded.csv"
        places_csv = data / "us_places.csv"
        for p in (stations_csv, places_csv):
            if not p.exists():
                raise CommandError(f"{p} not found. Run `python manage.py prepare_data` first.")

        with transaction.atomic():
            FuelStation.objects.all().delete()
            with open(stations_csv, newline="") as f:
                FuelStation.objects.bulk_create(
                    [
                        FuelStation(
                            opis_id=int(r["opis_id"]),
                            name=r["name"],
                            address=r["address"],
                            city=r["city"],
                            state=r["state"],
                            rack_id=int(r["rack_id"]) if r["rack_id"] else None,
                            retail_price=Decimal(r["retail_price"]),
                            latitude=float(r["latitude"]),
                            longitude=float(r["longitude"]),
                            geocode_source=r["geocode_source"],
                        )
                        for r in csv.DictReader(f)
                    ],
                    batch_size=2000,
                )

            Place.objects.all().delete()
            with open(places_csv, newline="") as f:
                Place.objects.bulk_create(
                    [
                        Place(
                            state=r["state"],
                            name=r["name"],
                            name_normalized=r["name_normalized"],
                            latitude=float(r["latitude"]),
                            longitude=float(r["longitude"]),
                        )
                        for r in csv.DictReader(f)
                    ],
                    batch_size=5000,
                )

        self.stdout.write(self.style.SUCCESS(
            f"Loaded {FuelStation.objects.count()} stations and {Place.objects.count()} places."
        ))
