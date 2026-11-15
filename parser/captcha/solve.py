"""Оркестратор: распознать проверку, выбрать решатель, вставить токен, сверить.

Главный принцип — проверка по факту, а не по попытке. После вставки токена
страница перечитывается: если признаков проверки нет, заход засчитан; если
есть, берётся следующая попытка. Кончились попытки — источник встаёт на паузу,
как и раньше, только теперь это крайний случай, а не первый.
"""

from __future__ import annotations

import asyncio
from typing import Callable, Optional

from .base import CaptchaError, Challenge, Solution
from .browser import apply_solution, fetch_image
from .detect import detect
from .local import LocalImageSolver
from .service import ServiceSolver
from .vision import VisionSolver

DEFAULT_FIELDS = {
    "image": 'input[name="captcha"], input[name="captcha-input"], #captcha',
    "recaptcha_v2": 'textarea[name="g-recaptcha-response"], #g-recaptcha-response',
    "recaptcha_v3": 'textarea[name="g-recaptcha-response"], #g-recaptcha-response',
    "hcaptcha": (
        'textarea[name="h-captcha-response"], #h-captcha-response, '
        'input[name="captcha-response"]'
    ),
    "turnstile": 'textarea[name="cf-turnstile-response"], #cf-turnstile-response',
    "yandex": 'input[name="smart-token"]',
}


class CaptchaSolverChain:
    def __init__(self, cfg: Optional[dict] = None, is_blocked: Optional[Callable[[str], Optional[str]]] = None):
        cfg = cfg or {}
        self.cfg = cfg
        self.attempts = max(1, int(cfg.get("attempts", 3)))
        self.timeout_sec = max(1.0, float(cfg.get("timeout_sec", 180)))
        self.settle_ms = max(0, int(cfg.get("settle_ms", 2500)))
        self.fields = {**DEFAULT_FIELDS, **(cfg.get("fields") or {})}
        self.submit_selector = str(cfg.get("submit_selector") or "").strip()
        self.min_confidence = max(0.0, min(1.0, float(cfg.get("min_confidence", 0.6))))
        self.solvers = self._build()
        self.on_event: Optional[Callable[[str, dict], None]] = None
        self.is_blocked = is_blocked or self._detect_only
        self.solved = 0
        self.spent_usd = 0.0

    @staticmethod
    def _detect_only(html: str) -> Optional[str]:
        """Запасная проверка: страница считается проверкой, если виджет опознан."""
        challenge = detect(html, "")
        return challenge.kind if challenge is not None else None


    def _build(self) -> list:
        strategy = str(self.cfg.get("strategy") or "chain").lower()
        local_cfg = self.cfg.get("local") or {}
        vision_cfg = self.cfg.get("vision") or {}
        service_cfg = self.cfg.get("service") or {}
        solvers: list = []
        if strategy in ("chain", "local") and local_cfg.get("enabled", True):
            solvers.append(LocalImageSolver(local_cfg))
        if strategy in ("chain", "vision") and vision_cfg.get("enabled", False):
            solvers.append(VisionSolver(vision_cfg))
        if strategy in ("chain", "service") and service_cfg.get("enabled", False):
            solvers.append(ServiceSolver({**service_cfg, "timeout_sec": self.timeout_sec}))
        return solvers

    def _event(self, kind: str, payload: dict) -> None:
        if self.on_event is not None:
            try:
                self.on_event(kind, payload)
            except Exception:
                pass

    async def _prepare(self, page, challenge: Challenge) -> None:
        if challenge.kind == "image" and not challenge.image_b64:
            challenge.image_b64 = await fetch_image(page, challenge.image_url)

    async def handle(self, page, url: str) -> bool:
        """True — страница чистая после решения. False — решить не вышло."""
        if not self.solvers:
            return False

        # Пробовал сначала чистить куки и перезагружать страницу - капча
        # возвращается на том же шаге, только время теряется.
        for attempt in range(1, self.attempts + 1):
            html = await page.content()
            challenge = detect(html, url)
            if challenge is None:
                return False
            if not challenge.solvable:
                self._event("unrecognised", {"attempt": attempt, "kind": challenge.kind})
                return False

            try:
                await self._prepare(page, challenge)
            except CaptchaError as exc:
                self._event("prepare_failed", {"attempt": attempt, "error": str(exc)})
                return False

            candidates: list[tuple[float, Solution, object]] = []
            for solver in self.solvers:
                if not solver.supports(challenge):
                    continue
                try:
                    solution: Solution = await asyncio.wait_for(
                        solver.solve(challenge), timeout=self.timeout_sec
                    )
                except (CaptchaError, asyncio.TimeoutError) as exc:
                    self._event(
                        "solve_failed",
                        {"attempt": attempt, "kind": challenge.kind, "solver": solver.name, "error": str(exc)},
                    )
                    continue

                self.spent_usd += solution.cost_usd
                candidates.append((solution.confidence, solution, solver))
                if solution.confidence >= self.min_confidence:
                    break
                self._event(
                    "low_confidence",
                    {
                        "attempt": attempt,
                        "solver": solver.name,
                        "confidence": solution.confidence,
                        "threshold": self.min_confidence,
                    },
                )

            if not candidates:
                continue

            # Сначала самый уверенный ответ. Отклонённый площадкой не отменяет
            # остальные: следующий решатель может прочитать иначе.
            candidates.sort(key=lambda item: item[0], reverse=True)
            for confidence, solution, solver in candidates:
                try:
                    await apply_solution(
                        page, challenge, solution, self.fields.get(challenge.kind, ""), self.submit_selector or None
                    )
                except CaptchaError as exc:
                    self._event("apply_failed", {"attempt": attempt, "error": str(exc)})
                    continue

                await page.wait_for_timeout(self.settle_ms)
                after = await page.content()
                if not self.is_blocked(after):
                    self.solved += 1
                    self._event(
                        "solved",
                        {
                            "attempt": attempt,
                            "kind": challenge.kind,
                            "solver": solver.name,
                            "cost_usd": solution.cost_usd,
                            "confidence": confidence,
                        },
                    )
                    return True
                self._event(
                    "rejected",
                    {"attempt": attempt, "kind": challenge.kind, "solver": solver.name},
                )
        return False
