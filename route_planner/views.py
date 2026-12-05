from urllib.parse import urlencode

from django.shortcuts import render
from django.urls import reverse
from django.views import View
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from route_planner.serializers import RouteRequestSerializer
from route_planner.services.planner import plan_trip

PLAN_PARAMS = ("start", "finish", "start_fuel_gallons", "stop_penalty", "max_off_route_miles")


def _query_data(query_params) -> dict:
    return {k: query_params.get(k) for k in PLAN_PARAMS if query_params.get(k) not in (None, "")}


def _as_query_value(value):
    if isinstance(value, dict):  # {"lat":..,"lon":..} -> "lat,lon"
        lat = value.get("lat", value.get("latitude"))
        lon = value.get("lon", value.get("lng", value.get("longitude")))
        return f"{lat},{lon}"
    return value


class HealthView(APIView):
    """Simple liveness check."""

    def get(self, request):
        return Response({"status": "ok"})


class RouteView(APIView):
    """Plan a trip.

    GET  /api/route/?start=Chicago, IL&finish=Dallas, TX
    POST /api/route/   {"start": "Chicago, IL", "finish": "Dallas, TX"}
    Optional: start_fuel_gallons, stop_penalty, max_off_route_miles.
    """

    def get(self, request):
        return self._plan(request, _query_data(request.query_params))

    def post(self, request):
        if not isinstance(request.data, dict):
            raise ValidationError({"body": ["Send a JSON object."]})
        return self._plan(request, request.data)

    def _plan(self, request, data):
        serializer = RouteRequestSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        params = serializer.validated_data
        result = plan_trip(
            params["start"], params["finish"],
            start_fuel_gallons=params.get("start_fuel_gallons"),
            stop_penalty=params.get("stop_penalty"),
            max_off_route_miles=params.get("max_off_route_miles"),
        )
        result.pop("_candidates", None)
        query = {k: _as_query_value(params[k]) for k in PLAN_PARAMS if params.get(k) is not None}
        result["map_url"] = request.build_absolute_uri(reverse("route-map") + "?" + urlencode(query))
        return Response(result)


class RouteMapView(View):
    """Interactive map of the planned route and fuel stops (same query parameters as GET /api/route/)."""

    def get(self, request):
        data = _query_data(request.GET)
        context = {"query": data}
        status = 200
        if not data:  # first visit: just show the form
            return render(request, "route_planner/map.html", context)
        try:
            serializer = RouteRequestSerializer(data=data)
            serializer.is_valid(raise_exception=True)
            p = serializer.validated_data
            context["plan"] = plan_trip(
                p["start"], p["finish"], start_fuel_gallons=p.get("start_fuel_gallons"),
                stop_penalty=p.get("stop_penalty"), max_off_route_miles=p.get("max_off_route_miles"),
            )
        except APIException as exc:
            status = exc.status_code
            context["error"] = exc.detail if isinstance(exc.detail, str) else _flatten(exc.detail)
        return render(request, "route_planner/map.html", context, status=status)


def _flatten(detail) -> str:
    if isinstance(detail, dict):
        return "; ".join(f"{k}: {_flatten(v)}" for k, v in detail.items())
    if isinstance(detail, list):
        return " ".join(_flatten(v) for v in detail)
    return str(detail)
