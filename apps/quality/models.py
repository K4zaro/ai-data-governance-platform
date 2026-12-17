import math

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from apps.catalog.models import Dataset, DatasetVersion


def default_weights():
    """Wagi 5 wymiarów domyślnie równe (Reguły Wyliczania Jakości)."""
    return {
        "completeness": 1,
        "uniqueness": 1,
        "accuracy": 1,
        "consistency": 1,
        "timeliness": 1,
    }


def _score_field(help_text):
    """Wynik wymiaru 0-100; NULL = wymiar nieoceniony (nie 0)."""
    return models.FloatField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0.0), MaxValueValidator(100.0)],
        help_text=help_text,
    )


def _score_range_check(field, name):
    return models.CheckConstraint(
        condition=models.Q(**{f"{field}__isnull": True})
        | models.Q(**{f"{field}__gte": 0.0, f"{field}__lte": 100.0}),
        name=name,
    )


class QualityRule(models.Model):
    class Dimension(models.TextChoices):
        ACCURACY = "ACCURACY", "Poprawność"
        CONSISTENCY = "CONSISTENCY", "Spójność"

    class Kind(models.TextChoices):
        RANGE = "RANGE", "Zakres wartości"
        REGEX = "REGEX", "Format (wyrażenie regularne)"
        ALLOWED_VALUES = "ALLOWED_VALUES", "Słownik wartości"
        CROSS_COLUMN = "CROSS_COLUMN", "Relacja między kolumnami"

    dataset = models.ForeignKey(Dataset, on_delete=models.CASCADE, related_name="quality_rules")
    dimension = models.CharField(max_length=20, choices=Dimension.choices)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    columns = models.JSONField(default=list, help_text="Nazwy kolumn, których dotyczy reguła")
    params = models.JSONField(default=dict, blank=True, help_text="Parametry zależne od rodzaju reguły")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "quality_rules"
        ordering = ["id"]

    def __str__(self):
        return f"{self.kind} ({self.dimension}) - {self.dataset}"


class QualityAssessment(models.Model):
    """Ocena jakości wersji zbioru. Każda ocena to osobny wiersz; starsze zostają."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Oczekuje"
        RUNNING = "RUNNING", "W toku"
        DONE = "DONE", "Zakończona"
        FAILED = "FAILED", "Błąd"

    version = models.ForeignKey(
        DatasetVersion, on_delete=models.CASCADE, related_name="quality_assessments"
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    error = models.TextField(blank=True, help_text="Przyczyna błędu (bez wartości z pliku)")
    started_at = models.DateTimeField(null=True, blank=True, help_text="Początek oceny (RUNNING)")
    completeness = _score_field("Kompletność 0-100; NULL = nieoceniona")
    uniqueness = _score_field("Unikalność 0-100; NULL = nieoceniona")
    accuracy = _score_field("Poprawność 0-100; NULL = nieoceniona")
    consistency = _score_field("Spójność 0-100; NULL = nieoceniona")
    timeliness = _score_field("Aktualność 0-100; NULL = nieoceniona")
    dqs = _score_field("Data Quality Score 0-100; NULL = brak ocenionych wymiarów")
    column_details = models.JSONField(
        default=dict, blank=True, help_text="Wyniki per kolumna, bez wartości z pliku"
    )
    evaluated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "quality_assessments"
        ordering = ["-id"]
        constraints = [
            _score_range_check(f, f"quality_assessment_{f}_0_100")
            for f in ("completeness", "uniqueness", "accuracy", "consistency", "timeliness", "dqs")
        ]

    def __str__(self):
        return f"Ocena {self.version} ({self.status})"


class QualitySettingsQuerySet(models.QuerySet):
    """Blokuje hurtowe usuwanie jedynego wiersza ustawień (jak AuditLogQuerySet)."""

    def delete(self):
        raise models.ProtectedError("Ustawień jakości nie można usunąć.", set())

    def _raw_delete(self, using):
        raise models.ProtectedError("Ustawień jakości nie można usunąć.", set())


class QualitySettings(models.Model):
    """Progi i wagi wymiarów. Zmienia tylko Administrator.

    Tabela ma zawsze jeden wiersz (id=1), utworzony migracją danych. Kod pobiera go
    przez `QualitySettings.load()`; drugiego wiersza nie da się dodać (ograniczenie
    w bazie), a jedyny wiersz nie daje się usunąć.
    """

    SINGLETON_ID = 1

    weights = models.JSONField(default=default_weights)
    dimension_threshold = models.FloatField(
        default=95.0,
        validators=[MinValueValidator(0.0), MaxValueValidator(100.0)],
        help_text="Próg ostrzeżenia dla wymiaru (%)",
    )
    dqs_threshold = models.FloatField(
        default=80.0,
        validators=[MinValueValidator(0.0), MaxValueValidator(100.0)],
        help_text="Próg alertu dla DQS (%)",
    )

    objects = models.Manager.from_queryset(QualitySettingsQuerySet)()

    def clean(self):
        super().clean()
        self._validate_weights()

    def _validate_weights(self):
        weights = self.weights
        if not isinstance(weights, dict) or set(weights) != set(default_weights()):
            raise ValidationError({"weights": "Podaj wagę dla każdego z pięciu wymiarów."})
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
            for value in weights.values()
        ):
            raise ValidationError({"weights": "Wagi muszą być skończonymi liczbami nieujemnymi."})
        if not any(value > 0 for value in weights.values()):
            raise ValidationError({"weights": "Co najmniej jedna waga musi być dodatnia."})

    class Meta:
        db_table = "quality_settings"
        verbose_name_plural = "quality settings"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id=1),
                name="quality_settings_single_row",
            ),
            models.CheckConstraint(
                condition=models.Q(dimension_threshold__gte=0.0, dimension_threshold__lte=100.0),
                name="quality_settings_dimension_threshold_0_100",
            ),
            models.CheckConstraint(
                condition=models.Q(dqs_threshold__gte=0.0, dqs_threshold__lte=100.0),
                name="quality_settings_dqs_threshold_0_100",
            ),
        ]

    @classmethod
    def load(cls) -> "QualitySettings":
        """Zwraca jedyny wiersz ustawień (tworzy go z wartościami domyślnymi, jeśli brak)."""
        obj, _ = cls.objects.get_or_create(pk=cls.SINGLETON_ID)
        return obj

    def save(self, *args, **kwargs):
        self._validate_weights()
        self.pk = self.SINGLETON_ID
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise models.ProtectedError("Ustawień jakości nie można usunąć.", {self})

    def __str__(self):
        return f"Progi: wymiar {self.dimension_threshold}%, DQS {self.dqs_threshold}%"
