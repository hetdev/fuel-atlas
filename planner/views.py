from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import caches
from django.http import FileResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET
from rest_framework import status
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from .catalog import resolve
from .geocoding import GeocodingError, sign_place, suggest
from .optimizer import RANGE, InsufficientCoverage
from .routing import NoRoute, RoutingError
from .serializers import PlaceSearchSerializer, RouteQuerySerializer
from .service import plan


def error(code, message, http_status):
    return Response({"error": {"code": code, "message": message}}, status=http_status)


def geocoding_unavailable():
    return error(
        "geocoding_unavailable",
        "Place search is temporarily unavailable. Try again or enter a US city and state or ZIP.",
        status.HTTP_502_BAD_GATEWAY,
    )


class IsolatedAnonRateThrottle(AnonRateThrottle):
    @property
    def cache(self):
        return caches["throttle"]


class PlaceSearchThrottle(IsolatedAnonRateThrottle):
    scope = "place_search"
    rate = "60/min"


class RouteThrottle(IsolatedAnonRateThrottle):
    scope = "route"
    rate = "30/min"


class PlaceSearchView(APIView):
    """Suggest US places for partial names and addresses."""

    throttle_classes = (PlaceSearchThrottle,)

    def get(self, request):
        serializer = PlaceSearchSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        try:
            matches = suggest(serializer.validated_data["q"])
        except GeocodingError:
            return geocoding_unavailable()
        return Response(
            {
                "results": [
                    {"label": place.label, "token": sign_place(place)}
                    for place in matches
                ]
            }
        )


class RouteView(APIView):
    """Plan a driving route between two US places."""

    http_method_names = ("get", "options")
    throttle_classes = (RouteThrottle,)

    def get(self, request):
        serializer = RouteQuerySerializer(data=request.query_params)
        try:
            valid = serializer.is_valid()
        except GeocodingError:
            return geocoding_unavailable()
        if not valid:
            # Preserve the error format consumed by the map and Postman collection.
            field, details = next(iter(serializer.errors.items()))
            if field == "initial_range":
                return error(
                    "invalid_range",
                    f"Check initial_range. Enter a number of miles above 0 "
                    f"and at most {RANGE}.",
                    status.HTTP_400_BAD_REQUEST,
                )
            if field in serializer.fields:
                return error(
                    "invalid_location",
                    f"Check {field.replace('_token', '')}. Enter a US place, address or ZIP, or select a suggestion.",
                    status.HTTP_400_BAD_REQUEST,
                )
            return error(details[0].code, str(details[0]), status.HTTP_400_BAD_REQUEST)

        inputs = serializer.validated_data
        initial = inputs["initial_range"]
        try:
            result, cached = plan(inputs["start"], inputs["finish"], initial)
        except InsufficientCoverage:
            return error(
                "insufficient_coverage",
                "No feasible plan found within 500 miles per tank using the available stations.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        except NoRoute:
            return error(
                "no_route",
                "No driving route connects these locations.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        except RoutingError:
            return error(
                "routing_unavailable",
                "Routing service unavailable. Please try again later.",
                status.HTTP_502_BAD_GATEWAY,
            )

        query_params = {}
        for name in ("start", "finish"):
            place = inputs[name]
            token_name = f"{name}_token"
            # Preserve old city/ZIP links and pin all geocoded locations to their coordinates.
            raw = request.query_params[name].strip()
            if token_name in request.query_params or resolve(raw) != place:
                query_params[name] = place.label
                query_params[token_name] = sign_place(place)
            else:
                query_params[name] = raw
        if initial != RANGE:
            query_params["initial_range"] = format(initial, "g")
        query = urlencode(query_params)
        url = request.build_absolute_uri(reverse("planner:map") + "?" + query)
        return Response(
            {
                "start": inputs["start"].label,
                "finish": inputs["finish"].label,
                "map_url": url,
                **result,
            },
            headers={"X-Route-Cache": "HIT" if cached else "MISS"},
        )


@require_GET
def map_view(request):
    response = render(
        request,
        "planner/map.html",
        {
            "location_fields": (
                ("start", "From", "Miami International Airport"),
                ("finish", "To", "Dolphin Mall"),
            )
        },
    )
    # OSM needs the referring site. Keep the trip's query string private.
    response["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


@require_GET
def state_boundaries(request):
    return FileResponse(
        (settings.BASE_DIR / "data/us-states.geojson").open("rb"),
        content_type="application/geo+json",
        headers={"Cache-Control": "public, max-age=86400"},
    )
