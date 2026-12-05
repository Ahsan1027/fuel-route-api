from django.db import models


class FuelStation(models.Model):
    """One US truck stop from the supplied fuel price file, with map coordinates."""

    class LocationSource(models.TextChoices):
        CENSUS = "census", "US Census place (offline)"
        NOMINATIM = "nominatim", "OpenStreetMap Nominatim (geocoded once, saved in repo)"

    opis_id = models.PositiveIntegerField(unique=True, help_text="OPIS Truckstop ID from the CSV")
    name = models.CharField(max_length=200)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=2, db_index=True)
    rack_id = models.PositiveIntegerField(null=True, blank=True)
    price = models.DecimalField(
        max_digits=10, decimal_places=8, help_text="Retail price per gallon (USD), cheapest row for this station"
    )
    price_rows = models.PositiveSmallIntegerField(default=1, help_text="How many price rows the CSV had")
    latitude = models.FloatField()
    longitude = models.FloatField()
    location_source = models.CharField(max_length=20, choices=LocationSource.choices)

    class Meta:
        ordering = ["opis_id"]  # noqa: RUF012 - standard Django Meta option

    def __str__(self) -> str:
        return f"{self.name} ({self.city}, {self.state}) ${self.price}"
