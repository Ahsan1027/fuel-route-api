"""Load in-memory data once at server start (instead of during the first request)."""

import logging

from django.db import DatabaseError

logger = logging.getLogger(__name__)


def warm_up() -> None:
    from route_planner.services.places import _town_points

    _town_points()  # builds the town index + nearest-town arrays
    try:
        from route_planner.services.stations import station_index

        station_index()
    except (RuntimeError, DatabaseError):  # not migrated / not imported yet - the API reports it on use
        logger.warning("Station data not loaded yet. Run: python manage.py import_stations")
