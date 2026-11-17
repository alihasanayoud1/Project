from django.core.cache import cache

KPI_CACHE_VERSION_KEY = "admin_kpi_version"


def kpi_cache_version() -> int:
    v = cache.get(KPI_CACHE_VERSION_KEY)
    if v is None:
        cache.set(KPI_CACHE_VERSION_KEY, 1, None)
        return 1
    return int(v)


def bump_kpi_version() -> None:
    try:
        cache.incr(KPI_CACHE_VERSION_KEY)
    except ValueError:
        cache.set(KPI_CACHE_VERSION_KEY, 1, None)
