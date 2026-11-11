"""Контракты решателя проверки.

Решатель — это отдельный объект с узким контрактом: определить, берётся ли он
за этот тип проверки, и вернуть токен. Где и как токен вставляется в страницу,
решает браузерный слой, а не решатель (ТЗ §11: операция проверяется по
фактическому состоянию страницы, а не по успешному клику).
"""

from dataclasses import dataclass, field
from typing import Optional, Protocol


class CaptchaError(RuntimeError):
    """Тип проверки распознан, но решить не удалось."""


class CaptchaUnsupported(CaptchaError):
    """Тип проверки не поддержан ни одним включённым решателем."""


KINDS = (
    "image",
    "recaptcha_v2",
    "recaptcha_v3",
    "hcaptcha",
    "turnstile",
    "yandex",
)


@dataclass
class Challenge:
    """Разобранная проверка: что именно на странице."""

    kind: str
    page_url: str
    image_url: Optional[str] = None
    sitekey: Optional[str] = None
    invisible: bool = False
    image_b64: Optional[str] = None
    hints: dict = field(default_factory=dict)

    @property
    def solvable(self) -> bool:
        if self.kind == "image":
            return bool(self.image_b64 or self.image_url)
        return bool(self.sitekey)


@dataclass
class Solution:
    token: str
    kind: str
    solver: str
    cost_usd: float = 0.0
    confidence: float = 1.0


class Solver(Protocol):
    name: str

    def supports(self, challenge: Challenge) -> bool: ...

    async def solve(self, challenge: Challenge) -> Solution: ...
