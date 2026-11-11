"""Автоматическое снятие проверки на странице источника.

Порядок по умолчанию — цепочка: локальный OCR для картинок, затем платный
сервис для виджетов (reCAPTCHA, hCaptcha, Turnstile, Яндекс). Если ничего не
сработало, источник встаёт на паузу и уходит уведомление владельцу — то же
поведение, что было до появления слоя.

Модули:
    base     — контракты: Challenge, Solution, ошибки
    detect   — распознавание типа проверки по HTML
    local    — OCR картинки на своём железе (ddddocr)
    service  — платный API, совместимый с rucaptcha/2captcha
    browser  — вставка токена в поля страницы
    solve    — оркестратор с попытками и сверкой результата
"""

from typing import Callable, Optional

from .base import CaptchaError, CaptchaUnsupported, Challenge, Solution
from .browser import apply_solution, fetch_image
from .detect import detect
from .local import LocalImageSolver
from .preprocess import variants
from .service import ServiceSolver
from .solve import CaptchaSolverChain
from .vision import VisionSolver


def build_solver(
    cfg: Optional[dict], is_blocked: Optional[Callable[[str], Optional[str]]] = None
) -> Optional[CaptchaSolverChain]:
    """Собирает цепочку по конфигу. None — слой выключен или нечем решать."""
    cfg = cfg or {}
    if not cfg.get("enabled", False):
        return None
    chain = CaptchaSolverChain(cfg, is_blocked=is_blocked)
    if not chain.solvers:
        return None
    return chain


__all__ = [
    "CaptchaError",
    "CaptchaUnsupported",
    "Challenge",
    "Solution",
    "CaptchaSolverChain",
    "LocalImageSolver",
    "ServiceSolver",
    "VisionSolver",
    "apply_solution",
    "build_solver",
    "detect",
    "fetch_image",
    "variants",
]
