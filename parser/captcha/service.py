"""Платный решатель: API, совместимое с rucaptcha/2captcha.

Контракт сервиса: POST на `/in.php` создаёт задачу и возвращает её номер,
GET на `/res.php` отдаёт `CAPCHA_NOT_READY` до готовности и токен после.
Имена методов задаются конфигом: у провайдеров они расходятся, и зашивать
их в код — значит ломаться при смене провайдера.

Ничего не решает само: это обёртка над чужими руками, которые проходят
проверку. Цена хода известна заранее и ограничена лимитом владельца.
"""

import asyncio
import json
import os
import urllib.parse
import urllib.request
from typing import Optional

from .base import CaptchaError, CaptchaUnsupported, Challenge, Solution

RETRYABLE = {
    "CAPCHA_NOT_READY",
    "ERROR_NO_SLOT_AVAILABLE",
    "ERROR_SERVER_ERROR",
    "ERROR_INTERNAL_SERVER_ERROR",
    "ERROR_SERVICE_UNAVAILABLE",
}

KEY_FIELD = {
    "recaptcha_v2": "googlekey",
    "recaptcha_v3": "googlekey",
}


class ServiceSolver:
    name = "service"

    def __init__(self, cfg: Optional[dict] = None):
        cfg = cfg or {}
        self.base = str(cfg.get("base_url") or "https://rucaptcha.com").rstrip("/")
        self.key_env = str(cfg.get("api_key_env") or "RU_CAPTCHA_KEY")
        self.poll_sec = max(0.0, float(cfg.get("poll_sec", 5)))
        self.timeout_sec = max(1.0, float(cfg.get("timeout_sec", 180)))
        self.http_timeout = max(1.0, float(cfg.get("http_timeout_sec", 20)))
        self.methods: dict = cfg.get("methods") or {}
        self.price_usd: dict = cfg.get("price_usd") or {}
        self.max_price = float(cfg.get("max_price_usd", 0.003))
        self.action = str(cfg.get("recaptcha_action") or "verify")
        self.min_score = float(cfg.get("recaptcha_min_score", 0.3))

    # --- цена и доступность ------------------------------------------------

    def price(self, kind: str) -> float:
        return float(self.price_usd.get(kind, 0.0))

    def affordable(self, kind: str) -> bool:
        return self.price(kind) <= self.max_price + 1e-9

    def methods_for(self, kind: str) -> Optional[str]:
        value = self.methods.get(kind)
        return str(value) if value else None

    def supports(self, challenge: Challenge) -> bool:
        if not challenge.solvable:
            return False
        if self.methods_for(challenge.kind) is None:
            return False
        return bool(os.environ.get(self.key_env, "")) and self.affordable(challenge.kind)

    # --- сеть --------------------------------------------------------------

    def _raw(self, path: str, fields: dict) -> dict:
        body = urllib.parse.urlencode(fields).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base}{path}",
            data=body,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        with urllib.request.urlopen(request, timeout=self.http_timeout) as response:
            text = response.read().decode("utf-8", "replace")
        return _parse(text)

    async def _post(self, path: str, fields: dict) -> dict:
        return await asyncio.to_thread(self._raw, path, fields)

    # --- решение -----------------------------------------------------------

    def _fields(self, challenge: Challenge) -> dict:
        key = os.environ.get(self.key_env, "")
        method = self.methods_for(challenge.kind)
        if not method:
            raise CaptchaUnsupported(f"{challenge.kind}: метод не задан в конфиге")
        fields: dict = {"key": key, "json": 1, "method": method, "pageurl": challenge.page_url}

        if challenge.kind == "image":
            body = challenge.image_b64 or ""
            fields["body"] = body.split(",", 1)[-1] if body.startswith("data:") else body
        else:
            if not challenge.sitekey:
                raise CaptchaError(f"{challenge.kind}: нет sitekey на странице")
            fields[KEY_FIELD.get(challenge.kind, "sitekey")] = challenge.sitekey

        if challenge.kind == "recaptcha_v2" and challenge.invisible:
            fields["invisible"] = 1
        if challenge.kind == "recaptcha_v3":
            fields["version"] = "v3"
            fields["action"] = self.action
            fields["min_score"] = self.min_score
        return fields

    async def solve(self, challenge: Challenge) -> Solution:
        if not os.environ.get(self.key_env, ""):
            raise CaptchaError(f"нет ключа сервиса в окружении: {self.key_env}")
        if not self.affordable(challenge.kind):
            raise CaptchaError(
                f"{challenge.kind}: цена {self.price(challenge.kind):.4f}$ выше лимита {self.max_price:.4f}$"
            )

        submitted = await self._post("/in.php", self._fields(challenge))
        if submitted.get("status") != 1:
            raise CaptchaError(f"задача не создана: {submitted.get('request') or submitted}")
        task_id = str(submitted.get("request"))

        deadline = asyncio.get_running_loop().time() + self.timeout_sec
        while asyncio.get_running_loop().time() < deadline:
            if self.poll_sec:
                await asyncio.sleep(self.poll_sec)
            answer = await self._post(
                "/res.php", {"key": os.environ.get(self.key_env, ""), "action": "get", "id": task_id, "json": 1}
            )
            if answer.get("status") == 1:
                token = str(answer.get("request") or "")
                if not token:
                    raise CaptchaError("сервис вернул пустой токен")
                return Solution(token, challenge.kind, self.name, self.price(challenge.kind))
            message = str(answer.get("request") or "")
            if message in RETRYABLE:
                continue
            if message.startswith("ERROR"):
                raise CaptchaError(f"сервис отказал: {message}")
        raise CaptchaError(f"сервис не ответил за {int(self.timeout_sec)} с")


def _parse(text: str) -> dict:
    """Ответ сервиса: JSON при `json=1`, иначе строка."""
    raw = (text or "").strip()
    if not raw:
        return {"status": 0, "request": "пустой ответ"}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        if raw == "CAPCHA_NOT_READY":
            return {"status": 0, "request": raw}
        if raw.startswith("ERROR"):
            return {"status": 0, "request": raw}
        return {"status": 1, "request": raw}
    if isinstance(data, dict):
        return data
    return {"status": 1, "request": str(data)}
