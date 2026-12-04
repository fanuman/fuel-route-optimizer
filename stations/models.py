from django.db import models


class FuelStation(models.Model):
    """A truck stop from the provided price list, with coordinates we added."""

    opis_id = models.PositiveIntegerField(unique=True)
    name = models.CharField(max_length=200)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=2, db_index=True)
    rack_id = models.PositiveIntegerField(null=True, blank=True)
    # The source file has up to 8 decimals (e.g. 3.00733333); keep them all.
    retail_price = models.DecimalField(max_digits=12, decimal_places=8)
    latitude = models.FloatField()
    longitude = models.FloatField()
    # How the coordinates were found: "gazetteer" (Census town centre) or
    # "nominatim" (OpenStreetMap lookup for towns the Census file lacks).
    geocode_source = models.CharField(max_length=20)

    class Meta:
        ordering = ["opis_id"]

    def __str__(self):
        return f"{self.name} ({self.city}, {self.state}) ${self.retail_price}"


class Place(models.Model):
    """US town/city centre from the Census Gazetteer.

    Used to resolve "City, ST" inputs locally, so most requests need no
    geocoding API call at all.
    """

    state = models.CharField(max_length=2)
    name = models.CharField(max_length=120)
    name_normalized = models.CharField(max_length=120)
    latitude = models.FloatField()
    longitude = models.FloatField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["state", "name_normalized"], name="unique_place_per_state"
            )
        ]

    def __str__(self):
        return f"{self.name}, {self.state}"
