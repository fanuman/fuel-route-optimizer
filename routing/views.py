from urllib.parse import urlencode

from django.shortcuts import render
from django.urls import reverse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import RoutePlanRequestSerializer
from .services.ors import RoutingError
from .services.planner import plan_trip


def _run(request, data):
    serializer = RoutePlanRequestSerializer(data=data)
    serializer.is_valid(raise_exception=True)
    v = serializer.validated_data
    result = plan_trip(v["start"], v["finish"], v.get("start_fuel_gallons"))

    params = {"start": v["start"], "finish": v["finish"]}
    if v.get("start_fuel_gallons") is not None:
        params["start_fuel_gallons"] = v["start_fuel_gallons"]
    result["map"]["url"] = request.build_absolute_uri(
        f"{reverse('route-map')}?{urlencode(params)}"
    )
    return result


_EXAMPLES = [
    OpenApiExample("New York to Los Angeles",
                   value={"start": "New York, NY", "finish": "Los Angeles, CA"}, request_only=True),
    OpenApiExample("Chicago to Houston, starting with 20 gallons",
                   value={"start": "Chicago, IL", "finish": "Houston, TX", "start_fuel_gallons": 20}, request_only=True),
    OpenApiExample("Coordinates (Seattle to Miami)",
                   value={"start": "47.6062,-122.3321", "finish": "25.7617,-80.1918"}, request_only=True),
    OpenApiExample("Street address (uses 1 geocoding call)",
                   value={"start": "1600 Pennsylvania Ave NW, Washington, DC", "finish": "Miami, FL"}, request_only=True),
    OpenApiExample("Error: outside the USA",
                   value={"start": "51.5072,-0.1276", "finish": "Denver, CO"}, request_only=True),
]
_RESPONSES = {
    200: OpenApiResponse(OpenApiTypes.OBJECT, description=(
        "Route summary, fuel totals (total_cost_usd includes initial_fuel), fuel_stops, "
        "map (url + GeoJSON) and meta (API call counts, cache hit, timings).")),
    400: OpenApiResponse(OpenApiTypes.OBJECT, description="Invalid input, location not in the USA, or no drivable route."),
    422: OpenApiResponse(OpenApiTypes.OBJECT, description="No fuel station within range somewhere on the route."),
    502: OpenApiResponse(OpenApiTypes.OBJECT, description="Routing service error."),
    503: OpenApiResponse(OpenApiTypes.OBJECT, description="Routing service unreachable or rate limited."),
}


class RoutePlanView(APIView):
    """Plan a trip: route, cheapest fuel stops, total fuel cost.

    POST {"start": "New York, NY", "finish": "Los Angeles, CA"}
    or GET ?start=New York, NY&finish=Los Angeles, CA
    """

    @extend_schema(
        summary="Plan a trip (query parameters)",
        parameters=[
            OpenApiParameter("start", str, required=True, description='e.g. "Chicago, IL" or "41.88,-87.63"'),
            OpenApiParameter("finish", str, required=True, description='e.g. "Denver, CO"'),
            OpenApiParameter("start_fuel_gallons", float, required=False,
                             description="Fuel in the tank at the start (0-50). Omit to start empty."),
        ],
        responses=_RESPONSES,
    )
    def get(self, request):
        if "start" not in request.query_params:
            return Response({
                "usage": 'POST {"start": "Chicago, IL", "finish": "Denver, CO"} '
                         "or GET ?start=...&finish=...",
            })
        return self._respond(request, request.query_params)

    @extend_schema(
        summary="Plan a trip",
        description=(
            "Returns the route, the cheapest fuel stops for a truck with a 500-mile range "
            "at 10 mpg, and the total fuel cost. Makes one routing API call; repeated trips "
            "are served from the cache with none. Open `map.url` from the response in a "
            "browser to see the route on a map."
        ),
        request=RoutePlanRequestSerializer,
        examples=_EXAMPLES,
        responses=_RESPONSES,
    )
    def post(self, request):
        return self._respond(request, request.data)

    def _respond(self, request, data):
        try:
            return Response(_run(request, data))
        except ValidationError as exc:
            return Response({"error": "Invalid input.", "fields": exc.detail},
                            status=status.HTTP_400_BAD_REQUEST)
        except RoutingError as exc:
            return Response({"error": exc.message}, status=exc.status)


def route_map(request):
    """HTML map of a planned trip (Leaflet + OpenStreetMap tiles).

    Reuses the cached plan, so opening the map makes no extra routing call.
    """
    try:
        result = _run(request, request.GET)
    except RoutingError as exc:
        return render(request, "routing/map.html", {"error": exc.message},
                      status=exc.status)
    except ValidationError as exc:
        fields = "; ".join(f"{k}: {' '.join(map(str, v))}" for k, v in exc.detail.items())
        return render(request, "routing/map.html", {"error": f"Invalid input. {fields}"},
                      status=status.HTTP_400_BAD_REQUEST)
    return render(request, "routing/map.html", {"result": result})
