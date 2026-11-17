from django.db.models import Q

HOUR_BUCKETS = (
    ("06-10", 6, 10),
    ("10-14", 10, 14),
    ("14-18", 14, 18),
    ("18-22", 18, 22),
    ("22-06", 22, 6),
)

HOUR_BUCKET_LABELS = tuple(label for label, _, _ in HOUR_BUCKETS)

WEEKDAY_CHOICES = (
    (0, "Monday"),
    (1, "Tuesday"),
    (2, "Wednesday"),
    (3, "Thursday"),
    (4, "Friday"),
    (5, "Saturday"),
    (6, "Sunday"),
)

WEEKDAY_LOOKUP = {0: 2, 1: 3, 2: 4, 3: 5, 4: 6, 5: 7, 6: 1}

INACTIVITY_CHOICES = (
    ("active", "Active (within threshold)"),
    ("inactive", "Inactive (exceeds threshold)"),
    ("never", "Never used"),
)


def bucket_for_hour(hour: int) -> str:
    for label, start, end in HOUR_BUCKETS:
        if start < end:
            if start <= hour < end:
                return label
        else:
            if hour >= start or hour < end:
                return label
    raise ValueError(f"Hour out of range: {hour}")


def hour_filter_q(bucket_label: str, field: str = "created_at") -> Q:
    for label, start, end in HOUR_BUCKETS:
        if label == bucket_label:
            lookup = f"{field}__hour"
            if start < end:
                return Q(**{f"{lookup}__gte": start, f"{lookup}__lt": end})
            return Q(**{f"{lookup}__gte": start}) | Q(**{f"{lookup}__lt": end})
    raise ValueError(f"Unknown bucket: {bucket_label}")


def weekday_filter_kwargs(python_weekday: int, field: str = "created_at") -> dict:
    return {f"{field}__week_day": WEEKDAY_LOOKUP[python_weekday]}
