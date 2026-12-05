"""API errors with a stable JSON shape:  {"error": {"code": "...", "message": "...", "details": ...}}"""

from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.views import exception_handler


class LocationError(APIException):
    """The start or finish could not be understood, or is outside the USA."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "invalid_location"
    default_detail = "Location could not be resolved."


class RouteNotFoundError(APIException):
    """The routing service has no driving route between the two points."""

    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    default_code = "route_not_found"
    default_detail = "No driving route was found between these locations."


class NoFuelPlanError(APIException):
    """A stretch of the route has no fuel station within the vehicle's range."""

    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    default_code = "no_fuel_plan"
    default_detail = "The trip cannot be completed with the available fuel stations."


class RoutingServiceError(APIException):
    """The external routing API failed or timed out."""

    status_code = status.HTTP_502_BAD_GATEWAY
    default_code = "routing_service_error"
    default_detail = "The routing service is unavailable. Please try again shortly."


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return None  # unexpected error -> Django's normal 500 handling
    detail = response.data
    code = getattr(exc, "default_code", "error")
    if isinstance(detail, dict) and set(detail) == {"detail"}:
        message, details = str(detail["detail"]), None
    elif isinstance(detail, dict):
        message, details, code = "Invalid request.", detail, "validation_error"
    else:
        message, details = str(detail), None
    if hasattr(exc, "get_codes") and isinstance(exc.get_codes(), str):
        code = exc.get_codes()
    body = {"error": {"code": code, "message": message}}
    if details is not None:
        body["error"]["details"] = details
    response.data = body
    return response
