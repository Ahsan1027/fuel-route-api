import math

from django.conf import settings
from rest_framework import serializers


class LocationField(serializers.JSONField):
    """A location is a string ("Chicago, IL", "41.88,-87.63", an address) or {"lat":..,"lon":..}."""

    def to_internal_value(self, data):
        if isinstance(data, (str, dict)):
            return data
        raise serializers.ValidationError('Use a string like "Chicago, IL" or an object {"lat": .., "lon": ..}.')


class FiniteFloatField(serializers.FloatField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not math.isfinite(value):
            self.fail("invalid")
        return value


class RouteRequestSerializer(serializers.Serializer):
    start = LocationField(help_text='Start in the USA, e.g. "Chicago, IL" or "41.8781,-87.6298".')
    finish = LocationField(help_text='Finish in the USA, e.g. "Dallas, TX".')
    start_fuel_gallons = FiniteFloatField(
        required=False, allow_null=True, min_value=0,
        help_text="Fuel already in the tank. Omit to start empty (fuel to the first stop is charged).",
    )
    stop_penalty = FiniteFloatField(
        required=False, min_value=0, max_value=1000,
        help_text="Minimum saving (USD) that justifies an extra stop. 0 = absolutely cheapest plan.",
    )
    max_off_route_miles = FiniteFloatField(
        required=False, min_value=0.5, max_value=25,
        help_text="How far from the road a station may be to count as on the route.",
    )

    def validate_start_fuel_gallons(self, value):
        tank = settings.VEHICLE["MAX_RANGE_MILES"] / settings.VEHICLE["MILES_PER_GALLON"]
        if value is not None and value > tank:
            raise serializers.ValidationError(f"Must be at most the tank size ({tank:g} gallons).")
        return value
