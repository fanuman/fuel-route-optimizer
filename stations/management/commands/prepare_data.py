"""One-time, offline data preparation (run once by the developer, not per request).

1. Reads the US Census Gazetteer "places" file (centre point of every US
   city/town/CDP) and writes a compact ``data/us_places.csv``.
2. Reads the fuel price CSV, drops Canadian rows, keeps one row per station
   (lowest listed price), and gives each station coordinates:
     * the Census centre of its town (most stations), or
     * an OpenStreetMap Nominatim lookup for towns the Census file lacks
       (max 1 request/second, results cached in ``data/geocode_cache.json``).
   Writes ``data/stations_geocoded.csv`` and lists unlocated stations in
   ``data/unlocated_stations.csv``.

The outputs are committed to the repo, so reviewers only need ``load_data``;
no geocoding happens at request time. Re-running is safe: cached Nominatim
answers are reused and failed lookups are retried.
"""

import csv
import io
import json
import os
import re
import time
import zipfile
from collections import Counter
from decimal import Decimal
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from stations.normalize import US_STATES, normalize_place, strip_gazetteer_suffix

GAZETTEER_URLS = [
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2025_Gazetteer/2025_Gaz_place_national.zip",
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/2024_Gaz_place_national.zip",
]
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "fuel-route-optimizer/1.0 (coding assessment; one-time geocoding)"
# Census names of consolidated city-counties, e.g. "Augusta-Richmond County
# consolidated government (balance)", "Lexington-Fayette urban county".
_CONSOLIDATED = re.compile(
    r"(consolidated|metropolitan|metro|unified) government|urban county|\(balance\)"
)
# OSM place types we accept as "the town" (not a county, state or road).
# suburb/neighbourhood/quarter are included because many small truck-stop
# communities are mapped that way; results are also checked against the state.
TOWN_TYPES = {"city", "town", "village", "hamlet", "municipality", "locality",
              "suburb", "neighbourhood", "quarter", "isolated_dwelling"}


class LookupFailed(Exception):
    """Network/server problem: don't cache, retry on the next run."""


class Command(BaseCommand):
    help = "Build data/us_places.csv and data/stations_geocoded.csv (one-time)."

    def add_arguments(self, parser):
        data = settings.DATA_DIR
        parser.add_argument("--prices", default=str(data / "fuel-prices-for-be-assessment.csv"))
        parser.add_argument("--gazetteer", default=None, help="Path to a Gaz_place_national .txt or .zip")
        parser.add_argument("--no-nominatim", action="store_true", help="Skip OSM lookups for unmatched towns")

    def handle(self, *args, **opts):
        data_dir = Path(settings.DATA_DIR)
        data_dir.mkdir(exist_ok=True)
        self.http = requests.Session()
        self.http.headers["User-Agent"] = USER_AGENT

        places, gaz_name = self._load_gazetteer(opts["gazetteer"], data_dir)
        self._write_places(places, data_dir / "us_places.csv")
        self.stdout.write(f"Census places ({gaz_name}): {len(places)}")

        stations = self._load_prices(Path(opts["prices"]))
        self.stdout.write(f"US stations after de-duplication: {len(stations)}")

        cache_path = data_dir / "geocode_cache.json"
        cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}

        found = Counter()
        alias_matches = set()
        missing = []
        failures = 0
        for st in stations:
            place, is_alias = self._match_place(places, st["state"], st["city"])
            if place:
                st["latitude"], st["longitude"] = place[1], place[2]
                st["geocode_source"] = "gazetteer_alias" if is_alias else "gazetteer"
                found[st["geocode_source"]] += 1
                if is_alias:
                    alias_matches.add(f"{st['city']}, {st['state']} -> {place[0]}")
                continue

            cache_key = f"{st['city']}|{st['state']}"
            if cache_key not in cache and not opts["no_nominatim"]:
                try:
                    cache[cache_key] = self._nominatim(st["city"], st["state"])
                    _atomic_write_json(cache_path, cache)
                except LookupFailed as exc:
                    failures += 1
                    self.stderr.write(f"  lookup failed (will retry next run): {st['city']}, {st['state']}: {exc}")
                    if failures >= 5 and found["nominatim"] == 0:
                        raise CommandError(
                            "Nominatim keeps failing; check your internet connection and re-run."
                        )
                time.sleep(1.1)  # Nominatim usage policy: max 1 request/second

            hit = cache.get(cache_key)
            if hit:
                st["latitude"], st["longitude"] = hit
                st["geocode_source"] = "nominatim"
                found["nominatim"] += 1
            else:
                missing.append(st)

        located = [s for s in stations if "latitude" in s]
        self._write_stations(located, data_dir / "stations_geocoded.csv")
        self._write_missing(missing, data_dir / "unlocated_stations.csv")

        self.stdout.write(self.style.SUCCESS(
            f"Located {len(located)} of {len(stations)} stations "
            f"(census: {found['gazetteer']}, census alias: {found['gazetteer_alias']}, "
            f"nominatim: {found['nominatim']}); "
            f"not located: {len(missing)} (see data/unlocated_stations.csv)"
        ))
        for m in sorted(alias_matches):
            self.stdout.write(f"  alias match: {m}")
        if missing:
            by_state = Counter(s["state"] for s in missing).most_common(10)
            self.stdout.write("  most unlocated by state: " + ", ".join(f"{s} {n}" for s, n in by_state))

    # --- Census Gazetteer ------------------------------------------------------
    def _load_gazetteer(self, path, data_dir):
        if path:
            raw, name = Path(path).read_bytes(), Path(path).name
        else:
            raw = name = None
            for url in GAZETTEER_URLS:  # use a previous download if present
                local = data_dir / Path(url).name
                if local.exists():
                    raw, name = local.read_bytes(), local.name
                    break
            if raw is None:
                for url in GAZETTEER_URLS:
                    self.stdout.write(f"Downloading {url}")
                    try:
                        resp = self.http.get(url, timeout=120)
                        resp.raise_for_status()
                    except requests.RequestException as exc:
                        self.stdout.write(f"  failed: {exc}")
                        continue
                    raw, name = resp.content, Path(url).name
                    (data_dir / name).write_bytes(raw)
                    break
        if raw is None:
            raise CommandError("Could not get the Census Gazetteer file; pass --gazetteer PATH.")

        if raw[:2] == b"PK":  # zip archive
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                txt = [n for n in zf.namelist() if n.endswith(".txt")]
                if not txt:
                    raise CommandError(f"No .txt file inside {name}.")
                raw = zf.read(txt[0])
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CommandError(f"Gazetteer file is not UTF-8: {exc}") from exc

        places = {}  # (state, normalized name) -> (display name, lat, lng, land area)
        consolidated = set()  # keys of consolidated city-county governments
        # Older Gazetteer files are tab-separated; the 2025 file uses "|".
        header = text.split("\n", 1)[0]
        delimiter = "|" if header.count("|") > header.count("\t") else "\t"
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
        reader.fieldnames = [f.strip() for f in reader.fieldnames]
        for row in reader:
            state = row["USPS"].strip()
            if state not in US_STATES:
                continue
            display = strip_gazetteer_suffix(row["NAME"])
            key = (state, normalize_place(display))
            land = float(row.get("ALAND") or 0)
            if _CONSOLIDATED.search(row["NAME"]):
                consolidated.add(key)
            # Same name twice in a state (e.g. a city and a CDP): keep the larger.
            if key not in places or land > places[key][3]:
                places[key] = (display, float(row["INTPTLAT"]), float(row["INTPTLONG"]), land)

        # Fallback aliases (same state only, never overriding a real place):
        #   "LASALLE" for "LaSalle"/"La Salle": spacing differs between sources;
        #   "AUGUSTA" for "Augusta-Richmond County", "LOUISVILLE" for
        #   "Louisville/Jefferson County": consolidated city-counties only;
        #   "BOISE" for "Boise City".
        aliases = {}
        for (state, norm), value in places.items():
            alts = {norm.replace(" ", "")}
            if (state, norm) in consolidated:
                alts.add(normalize_place(re.split(r"[-/]", value[0])[0]))
            if norm.endswith(" CITY"):
                alts.add(norm[: -len(" CITY")])
            for alt in alts:
                k = (state, alt)
                if alt and k not in places and (k not in aliases or value[3] > aliases[k][3]):
                    aliases[k] = value
        self.aliases = aliases
        return places, name

    def _match_place(self, places, state, city):
        """Return (place, is_alias). Real names win over aliases."""
        norm = normalize_place(city)
        for table, is_alias in ((places, False), (self.aliases, True)):
            for key in ((state, norm), (state, norm.replace(" ", ""))):
                if key in table:
                    return table[key], is_alias
        return None, False

    def _write_places(self, places, path):
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["state", "name", "name_normalized", "latitude", "longitude"])
            # Real names plus aliases, so "Augusta, GA" also resolves locally
            # at request time.
            rows = {**{k: v for k, v in self.aliases.items() if k not in places}, **places}
            for (state, norm), (display, lat, lng, _) in sorted(rows.items()):
                w.writerow([state, display, norm, f"{lat:.6f}", f"{lng:.6f}"])

    # --- Fuel prices -------------------------------------------------------------
    def _load_prices(self, path):
        if not path.exists():
            raise CommandError(f"Fuel price file not found: {path}")
        best = {}
        with open(path, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                state = row["State"].strip().upper()
                if state not in US_STATES:  # drops Canadian provinces
                    continue
                opis = int(row["OPIS Truckstop ID"])
                price = Decimal(row["Retail Price"].strip())
                # Some stations are listed several times with different prices
                # (sometimes under slightly different names); keep the row with
                # the lowest price, which is what a driver would pay.
                if opis in best and best[opis]["retail_price"] <= price:
                    continue
                best[opis] = {
                    "opis_id": opis,
                    "name": row["Truckstop Name"].strip(),
                    "address": row["Address"].strip(),
                    "city": row["City"].strip(),
                    "state": state,
                    "rack_id": row["Rack ID"].strip(),
                    "retail_price": price,
                }
        return list(best.values())

    def _nominatim(self, city, state):
        """Return [lat, lng], or None if OSM has no matching town.
        Raises LookupFailed on network/server errors (not cached)."""
        params = {
            "city": city, "state": US_STATES[state], "country": "USA",
            "countrycodes": "us", "addressdetails": 1, "format": "jsonv2", "limit": 3,
        }
        try:
            resp = self.http.get(NOMINATIM_URL, params=params, timeout=20)
            resp.raise_for_status()
            results = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise LookupFailed(str(exc)) from exc

        for r in results:
            addr_state = (r.get("address") or {}).get("state", "")
            kind = r.get("addresstype") or r.get("type")
            if addr_state.lower() == US_STATES[state].lower() and kind in TOWN_TYPES:
                return [float(r["lat"]), float(r["lon"])]
        return None  # a real "not found": safe to cache

    def _write_stations(self, stations, path):
        cols = ["opis_id", "name", "address", "city", "state", "rack_id",
                "retail_price", "latitude", "longitude", "geocode_source"]
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for st in sorted(stations, key=lambda s: s["opis_id"]):
                w.writerow({**st, "latitude": f"{st['latitude']:.6f}",
                            "longitude": f"{st['longitude']:.6f}"})

    def _write_missing(self, stations, path):
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["opis_id", "name", "address", "city", "state"])
            for st in sorted(stations, key=lambda s: (s["state"], s["city"])):
                w.writerow([st["opis_id"], st["name"], st["address"], st["city"], st["state"]])


def _atomic_write_json(path: Path, data) -> None:
    """Write via a temp file so Ctrl-C can't leave half-written JSON."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    os.replace(tmp, path)
