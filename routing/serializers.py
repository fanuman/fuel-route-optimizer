import math

from django.conf import settings
from rest_framework import serializers


class RoutePlanRequestSerializer(serializers.Serializer):
    start = serializers.CharField(
        max_length=200,
        help_text='"City, ST" (e.g. "Chicago, IL"), "lat,lng", or a US address.',
    )
    finish = serializers.CharField(max_length=200)
    start_fuel_gallons = serializers.FloatField(
        required=False, allow_null=True, min_value=0,
        help_text="Fuel in the tank at the start. Omit to start empty.",
    )

    def validate_start_fuel_gallons(self, value):
        tank = settings.VEHICLE_RANGE_MILES / settings.VEHICLE_MPG
        if value is not None and not math.isfinite(value):
            raise serializers.ValidationError("Must be a finite number.")
        if value is not None and value > tank:
            raise serializers.ValidationError(f"Tank holds at most {tank:g} gallons.")
        return value
