"""API tests. The routing service is mocked, so these never hit the network."""

from decimal import Decimal
from unittest import mock

import numpy as np
import pytest
from django.core.cache import cache

from routing.services import ors
from routing.services.station_index import reset_station_index
from stations.models import FuelStation, Place


@pytest.fixture(autouse=True)
def _clean():
    cache.clear()
    reset_station_index()
    yield
    cache.clear()
    reset_station_index()


@pytest.fixture
def world(db):
    """A straight east-west road along latitude 40 from lng -105 to -95
    (~530 miles) with three stations near it and one far away."""
    Place.objects.create(state="CO", name="Westville", name_normalized="WESTVILLE",
                         latitude=40.0, longitude=-105.0)
    Place.objects.create(state="MO", name="Saint Eastburg", name_normalized="SAINT EASTBURG",
                         latitude=40.0, longitude=-95.0)
    rows = [
        (1, "West Stop", 40.0, -104.95, "3.900"),   # near start, pricey
        (2, "Cheap Middle", 40.02, -101.0, "3.100"),  # ~210 mi, cheapest
        (3, "East Stop", 40.0, -97.0, "3.500"),     # ~425 mi
        (4, "Far Away", 43.0, -100.0, "2.000"),     # 200 mi off route: ignored
    ]
    for opis, name, lat, lng, price in rows:
        FuelStation.objects.create(
            opis_id=opis, name=name, address="I-70", city="Town", state="KS",
            retail_price=Decimal(price), latitude=lat, longitude=lng,
            geocode_source="gazetteer",
        )


def fake_route(*args, **kwargs):
    lngs = np.linspace(-105.0, -95.0, 200)
    coords = np.column_stack((lngs, np.full_like(lngs, 40.0)))
    return ors.Route(coordinates=coords, distance_miles=530.0, duration_seconds=8 * 3600)


@pytest.mark.django_db
def test_plan_returns_cheapest_stops_and_total(client, world, settings):
    settings.ORS_API_KEY = "test"
    with mock.patch.object(ors, "directions", side_effect=fake_route) as directions:
        resp = client.post("/api/route/", {"start": "Westville, CO", "finish": "St. Eastburg, Missouri"},
                           content_type="application/json")
    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert directions.call_count == 1
    assert body["meta"]["routing_api_calls"] == 1
    assert body["meta"]["geocoding_api_calls"] == 0
    assert body["start"]["resolved_by"] == "local_places"

    names = [s["name"] for s in body["fuel_stops"]]
    assert "Far Away" not in names
    # Start empty -> buy only enough at the pricey first stop to reach the cheap one,
    # then fill up there (the rest of the trip fits in one tank).
    assert names[:2] == ["West Stop", "Cheap Middle"]
    assert body["fuel"]["total_gallons"] == pytest.approx(53.0, abs=0.05)
    # ~2.65 mi from the start to the first station, priced there.
    assert body["fuel"]["initial_fuel"]["gallons"] == pytest.approx(0.27, abs=0.02)
    expected = body["fuel"]["initial_fuel"]["cost_usd"] + sum(
        s["gallons"] * s["price_per_gallon"] for s in body["fuel_stops"]
    )
    assert body["fuel"]["total_cost_usd"] == pytest.approx(expected, abs=0.05)
    assert all(s["gallons"] <= 50 for s in body["fuel_stops"])
    kinds = [f["properties"]["kind"] for f in body["map"]["geojson"]["features"]]
    assert kinds[:3] == ["route", "start", "finish"]
    assert body["map"]["url"].startswith("http://testserver/api/route/map/?")


@pytest.mark.django_db
def test_repeat_request_is_served_from_cache(client, world, settings):
    settings.ORS_API_KEY = "test"
    payload = {"start": "Westville, CO", "finish": "Saint Eastburg, MO"}
    with mock.patch.object(ors, "directions", side_effect=fake_route) as directions:
        client.post("/api/route/", payload, content_type="application/json")
        second = client.post("/api/route/", payload, content_type="application/json").json()
        client.get("/api/route/map/", payload)
    assert directions.call_count == 1
    assert second["meta"]["cached"] is True
    assert second["meta"]["routing_api_calls"] == 0


@pytest.mark.django_db
def test_coordinates_input_and_outside_usa(client, world, settings):
    settings.ORS_API_KEY = "test"
    with mock.patch.object(ors, "directions", side_effect=fake_route):
        ok = client.get("/api/route/", {"start": "40.0,-105.0", "finish": "40.0,-95.0"})
        bad = client.get("/api/route/", {"start": "51.5,-0.12", "finish": "40.0,-95.0"})
    assert ok.status_code == 200
    assert ok.json()["start"]["resolved_by"] == "coordinates"
    assert bad.status_code == 400


@pytest.mark.django_db
def test_validation_errors(client, world):
    resp = client.post("/api/route/", {"start": "Westville, CO"}, content_type="application/json")
    assert resp.status_code == 400
    assert "finish" in resp.json()["fields"]
    nan = client.post("/api/route/", {"start": "Westville, CO", "finish": "Saint Eastburg, MO",
                                     "start_fuel_gallons": "nan"}, content_type="application/json")
    assert nan.status_code == 400


@pytest.mark.django_db
def test_unreachable_gap_returns_422(client, world, settings):
    settings.ORS_API_KEY = "test"
    settings.VEHICLE_RANGE_MILES = 150  # gaps between our stations are ~210 mi
    with mock.patch.object(ors, "directions", side_effect=fake_route):
        resp = client.post("/api/route/", {"start": "Westville, CO", "finish": "Saint Eastburg, MO"},
                           content_type="application/json")
    assert resp.status_code == 422
    assert "No fuel station" in resp.json()["error"]


@pytest.mark.django_db
def test_map_page_renders(client, world, settings):
    settings.ORS_API_KEY = "test"
    with mock.patch.object(ors, "directions", side_effect=fake_route):
        resp = client.get("/api/route/map/", {"start": "Westville, CO", "finish": "Saint Eastburg, MO"})
    assert resp.status_code == 200
    assert b"route-geojson" in resp.content
    assert b"Cheap Middle" in resp.content


def test_directions_request_uses_new_host_and_snap_radius(settings):
    """The ORS call widens road snapping (town centres can be >350 m from a
    road) and goes to the api.heigit.org host."""
    settings.ORS_API_KEY = "test"
    fake = mock.Mock(status_code=200)
    fake.json.return_value = {"features": [{
        "geometry": {"coordinates": [[-105.0, 40.0], [-95.0, 40.0]]},
        "properties": {"summary": {"distance": 530.0, "duration": 28800}},
    }]}
    session = mock.Mock()
    session.post.return_value = fake
    with mock.patch.object(ors, "_session", return_value=session):
        route = ors.directions(40.0, -105.0, 40.0, -95.0)
    url = session.post.call_args.args[0]
    body = session.post.call_args.kwargs["json"]
    assert url.startswith(settings.ORS_BASE_URL + "/openrouteservice/v2/directions/")
    assert body["radiuses"] == [settings.ORS_SNAP_RADIUS_METERS] * 2
    assert body["units"] == "mi"
    assert route.distance_miles == 530.0


def test_ors_errors_map_to_clear_statuses(settings):
    settings.ORS_API_KEY = "test"
    for code, expected in ((401, 500), (429, 503), (404, 400), (500, 502)):
        session = mock.Mock()
        session.post.return_value = mock.Mock(status_code=code, json=mock.Mock(return_value={}))
        with mock.patch.object(ors, "_session", return_value=session):
            with pytest.raises(ors.RoutingError) as err:
                ors.directions(40.0, -105.0, 40.0, -95.0)
        assert err.value.status == expected


@pytest.mark.django_db
def test_api_docs_and_schema(client):
    schema = client.get("/api/schema/")
    assert schema.status_code == 200
    assert b"/api/route/" in schema.content
    assert client.get("/api/docs/").status_code == 200
    assert client.get("/").status_code in (301, 302)
