from django.core.signing import BadSignature
from rest_framework import serializers

from .catalog import resolve
from .geocoding import selected_place, suggest
from .optimizer import RANGE


class PlaceSearchSerializer(serializers.Serializer):
    q = serializers.CharField(min_length=3, max_length=240)


class RouteQuerySerializer(serializers.Serializer):
    """Resolve both endpoints to places in the US."""

    start = serializers.CharField(max_length=240)
    finish = serializers.CharField(max_length=240)
    start_token = serializers.CharField(max_length=2048, required=False)
    finish_token = serializers.CharField(max_length=2048, required=False)
    # Miles of range at the start: a full tank unless the caller says otherwise.
    initial_range = serializers.FloatField(max_value=RANGE, min_value=0, default=RANGE)

    def validate_initial_range(self, value):
        value = round(value, 1)
        if value <= 0:
            raise serializers.ValidationError("Enter a number of miles above 0.")
        return value

    def validate(self, attrs):
        places = {}
        for field in ("start", "finish"):
            value = attrs[field]
            if token := attrs.get(f"{field}_token"):
                try:
                    place = selected_place(token, value)
                except BadSignature as exc:
                    raise serializers.ValidationError(
                        {field: "Select the location again from the suggestions."}
                    ) from exc
            else:
                place = resolve(value)
                if not place:
                    results = suggest(value)
                    place = results[0] if results else None
            if not place:
                raise serializers.ValidationError(
                    {field: "No matching US location found."}
                )
            places[field] = place
        if places["start"].point == places["finish"].point:
            raise serializers.ValidationError(
                "Choose two different locations.", code="same_location"
            )
        return places | {"initial_range": attrs["initial_range"]}
