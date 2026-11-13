"""Решатель картинки через модель со зрением.

Современные VLM читают искажённый текст лучше узкой OCR-модели: они не
привязаны к одному алфавиту и не теряют символ на незнакомом шуме. Цена —
копейки за картинку: у DeepSeek Flash вход $0,15 за миллион токенов вне пика,
а картинка 160×60 стоит несколько сотен токенов.

Запрос идёт в OpenAI-совместимый `/chat/completions`. Ключ берётся только из
окружения: в конфиге хранится имя переменной, не значение.
"""

import asyncio
import base64
import json
import os
import re
import urllib.error
import urllib.request
from typing import Optional

from .base import CaptchaError, Challenge, Solution

DEFAULT_PROMPT = (
    "На картинке капча. Верни только символы кода, без пробелов, кавычек и "
    "пояснений. Сохраняй регистр символов. Если какой-то символ неразборчив — "
    "верни наиболее вероятный."
)

CODE_RE = re.compile(r"[A-Za-z0-9]+")


def _mime(payload: bytes) -> str:
    if payload[:2] == b"\xff\xd8":
        return "image/jpeg"
    if payload[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "image/webp"
    if payload[:3] == b"GIF":
        return "image/gif"
    return "image/png"


class VisionSolver:
    name = "vision"

    def __init__(self, cfg: Optional[dict] = None):
        cfg = cfg or {}
        self.base_url = str(cfg.get("base_url") or "https://api.deepseek.com").rstrip("/")
        self.model = str(cfg.get("model") or "deepseek-flash")
        self.key_env = str(cfg.get("api_key_env") or "DEEPSEEK_API_KEY")
        self.timeout_sec = max(1.0, float(cfg.get("timeout_sec", 45)))
        self.max_tokens = max(4, int(cfg.get("max_tokens", 16)))
        self.prompt = str(cfg.get("prompt") or DEFAULT_PROMPT)
        self.price_input = float(cfg.get("price_input_usd", 0.15))
        self.price_output = float(cfg.get("price_output_usd", 0.60))

    def supports(self, challenge: Challenge) -> bool:
        return (
            challenge.kind == "image"
            and bool(challenge.image_b64)
            and bool(os.environ.get(self.key_env, ""))
        )

    def _body(self, challenge: Challenge) -> bytes:
        payload = base64.b64decode(challenge.image_b64)
        uri = f"data:{_mime(payload)};base64,{challenge.image_b64}"
        return json.dumps(
            {
                "model": self.model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": self.prompt},
                            {"type": "image_url", "image_url": {"url": uri}},
                        ],
                    }
                ],
                "max_tokens": self.max_tokens,
                "temperature": 0,
            }
        ).encode("utf-8")

    def _raw(self, body: bytes) -> dict:
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {os.environ.get(self.key_env, '')}",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_sec) as response:
                return json.loads(response.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200]
            raise CaptchaError(f"модель отказала ({exc.code}): {detail}") from exc
        except urllib.error.URLError as exc:
            raise CaptchaError(f"модель недоступна: {exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise CaptchaError(f"ответ модели не JSON: {exc}") from exc

    async def _post(self, body: bytes) -> dict:
        return await asyncio.to_thread(self._raw, body)

    def _cost(self, usage: dict) -> float:
        prompt = float(usage.get("prompt_tokens") or 0)
        completion = float(usage.get("completion_tokens") or 0)
        return round(
            prompt / 1_000_000 * self.price_input + completion / 1_000_000 * self.price_output, 8
        )

    async def solve(self, challenge: Challenge) -> Solution:
        if not os.environ.get(self.key_env, ""):
            raise CaptchaError(f"нет ключа модели в окружении: {self.key_env}")
        if not challenge.image_b64:
            raise CaptchaError("картинка проверки не получена")

        answer = await self._post(self._body(challenge))
        choices = answer.get("choices") or []
        if not choices:
            raise CaptchaError(f"модель не вернула ответ: {str(answer)[:200]}")
        message = choices[0].get("message") or {}
        text = str(message.get("content") or "").strip()
        if not text:
            raise CaptchaError("модель вернула пустой ответ")

        codes = CODE_RE.findall(text)
        if not codes:
            raise CaptchaError(f"в ответе нет кода: {text[:120]!r}")
        token = max(codes, key=len)
        confidence = 1.0 if len(codes) == 1 else 0.6
        return Solution(token, challenge.kind, self.name, self._cost(answer.get("usage") or {}), confidence)
