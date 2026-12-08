from urllib.parse import urlencode

from django.shortcuts import render
from django.urls import reverse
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


class RoutePlanView(APIView):
    """Plan a trip: route, cheapest fuel stops, total fuel cost.

    POST {"start": "New York, NY", "finish": "Los Angeles, CA"}
    or GET ?start=New York, NY&finish=Los Angeles, CA
    """

    def get(self, request):
        if "start" not in request.query_params:
            return Response({
                "usage": 'POST {"start": "Chicago, IL", "finish": "Denver, CO"} '
                         "or GET ?start=...&finish=...",
            })
        return self._respond(request, request.query_params)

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
