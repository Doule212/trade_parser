"""Реестр адаптеров. Новый источник подключается здесь одной строкой."""

from .avito import AvitoSource
from .base import (
    CircuitBreaker,
    Fetcher,
    FixtureFetcher,
    PlaywrightFetcher,
    RateLimiter,
    SourceError,
    SourcePaused,
    FetchError,
    looks_blocked,
)
from .catalog import make_adapter
from .dns_util import DnsUtilSource

ADAPTERS = {
    "avito": AvitoSource,
    "dns_util": DnsUtilSource,
    "sitilink_util": make_adapter("sitilink_util"),
    "mvideo_util": make_adapter("mvideo_util"),
}


def build_adapter(name: str, cfg: dict, fetcher: Fetcher):
    try:
        adapter_cls = ADAPTERS[name]
    except KeyError as exc:
        raise SourceError(f"источник не реализован: {name}") from exc
    return adapter_cls(cfg, fetcher)


__all__ = [
    "ADAPTERS",
    "build_adapter",
    "CircuitBreaker",
    "Fetcher",
    "FixtureFetcher",
    "PlaywrightFetcher",
    "RateLimiter",
    "SourceError",
    "SourcePaused",
    "FetchError",
    "looks_blocked",
]
