"""All fuel stations held in memory as numpy arrays.

Loaded from the database once per process (about 6,600 rows, well under 1 MB),
so a request never queries the stations table.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass

import numpy as np

from stations.models import FuelStation

_lock = threading.Lock()
_index = None


@dataclass
class StationIndex:
    ids: np.ndarray
    lat: np.ndarray
    lng: np.ndarray
    price: np.ndarray
    details: list  # dicts, same order as the arrays
    version: str  # changes whenever the station data changes (cache keys)

    def __len__(self):
        return len(self.ids)


def get_station_index() -> StationIndex:
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                _index = _build()
    return _index


def reset_station_index():
    """Forget the cached index (used by tests and after reloading data)."""
    global _index
    with _lock:
        _index = None


def _build() -> StationIndex:
    rows = list(
        FuelStation.objects.values(
            "opis_id", "name", "address", "city", "state", "retail_price", "latitude", "longitude"
        )
    )
    digest = hashlib.sha256()
    for r in rows:
        digest.update(f'{r["opis_id"]}:{r["retail_price"]}:{r["latitude"]}:{r["longitude"]};'.encode())
    return StationIndex(
        version=digest.hexdigest()[:12],
        ids=np.array([r["opis_id"] for r in rows], dtype=np.int64),
        lat=np.array([r["latitude"] for r in rows], dtype=float),
        lng=np.array([r["longitude"] for r in rows], dtype=float),
        price=np.array([float(r["retail_price"]) for r in rows], dtype=float),
        details=rows,
    )
