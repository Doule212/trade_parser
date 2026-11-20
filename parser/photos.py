"""Характеристики с фотографий карточки.

В объявлениях часто есть скриншот «О системе», CPU-Z или dxdiag — там точные
данные, которых нет в тексте. Модуль читает такой скриншот моделью со зрением
и **сверяет** с описанием, а не подменяет его молча: расхождение попадает в
список конфликтов и снижает уверенность (ТЗ §85, §100).

Чего нет на картинке — остаётся None. Выдуманных значений не бывает.
"""

import base64
import json
import os
import re
import secrets
import urllib.error
import urllib.request
from typing import Optional

from .models import Offer, Spec

PROMPT = (
    "На изображении может быть скриншот характеристик компьютера (Windows "
    "«О системе», CPU-Z, AIDA64, dxdiag) или обычное фото товара.\n"
    "Верни СТРОГО один JSON без пояснений и без markdown:\n"
    '{"kind":"system|cpu_z|dxdiag|spec_list|photo|other",'
    '"cpu":null,"gpu":null,"ram_gb":null,"storage_gb":null,'
    '"screen_in":null,"os":null,"model":null}\n'
    "Правила: значения только те, что видно на картинке; чего нет — null; "
    "числа без единиц; модель — точное название, если оно написано."
)

# Поля, которые имеет смысл брать с фото и сверять с текстом.
FIELDS = ("cpu", "gpu", "ram_gb", "storage_gb", "screen_in", "os", "model")

JSON_RE = re.compile(r"\{.*\}", re.DOTALL)
# Потолок картинки в памяти: фото Авито редко больше мегабайта.
MAX_IMAGE_BYTES = 6 * 1024 * 1024
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)


def _mime(payload: bytes) -> str:
    if payload[:2] == b"\xff\xd8":
        return "image/jpeg"
    if payload[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "image/webp"
    if payload[:3] == b"GIF":
        return "image/gif"
    return "image/jpeg"


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _norm(key: str, value) -> str:
    if key in ("ram_gb", "storage_gb"):
        return _digits(value)
    if key == "screen_in":
        return str(value).replace(",", ".").strip()
    return re.sub(r"\s+", "", str(value or "")).lower()


def parse_answer(text: str) -> dict:
    """Достаёт JSON из ответа модели, даже если тот обёрнут в текст."""
    match = JSON_RE.search(text or "")
    if not match:
        return {}
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: data.get(key) for key in FIELDS + ("kind",)}


def merge(offer: Offer, photo: dict, source: str, confidence: float = 0.85) -> list[str]:
    """Дополняет характеристики с фото и возвращает список расхождений."""
    conflicts: list[str] = []
    for key in FIELDS:
        value = photo.get(key)
        if value in (None, "", "null"):
            continue
        existing = offer.specs.get(key)
        if existing is None:
            offer.specs[key] = Spec(key, str(value), "photo", confidence, source[:120])
            continue
        if _norm(key, existing.value) != _norm(key, value):
            conflicts.append(f"{key}: в описании «{existing.value}», на фото «{value}»")
            existing.confidence = min(existing.confidence, 0.5)
            offer.specs[f"{key}_photo"] = Spec(
                f"{key}_photo", str(value), "photo", confidence, source[:120]
            )
    return conflicts


class PhotoReader:
    """Чтение скриншотов моделью со зрением. Выключен без ключа."""

    name = "photos"

    def __init__(self, cfg: Optional[dict] = None):
        cfg = cfg or {}
        self.base_url = str(cfg.get("base_url") or "https://api.deepseek.com").rstrip("/")
        self.model = str(cfg.get("model") or "deepseek-flash")
        self.key_env = str(cfg.get("api_key_env") or "DEEPSEEK_API_KEY")
        self.timeout_sec = max(5.0, float(cfg.get("timeout_sec", 45)))
        self.max_images = max(1, int(cfg.get("max_images", 3)))
        self.max_per_cycle = max(0, int(cfg.get("max_per_cycle", 40)))
        # Модель думает перед ответом, и на маленьком потолке рассуждение
        # съедает весь бюджет: content приходит пустым с finish_reason=length.
        self.max_tokens = max(300, int(cfg.get("max_tokens", 900)))
        self.prompt = str(cfg.get("prompt") or PROMPT)
        self.price_input = float(cfg.get("price_input_usd", 0.15))
        self.price_output = float(cfg.get("price_output_usd", 0.60))
        # OpenCode Go требует стабильный идентификатор сессии в каждом запросе.
        self.session_header = str(cfg.get("session_header") or "").strip()
        self.session_id = str(cfg.get("session_id") or "").strip()
        if self.session_header and not self.session_id:
            self.session_id = "ses_" + secrets.token_hex(8)
        self.calls = 0
        self.errors = 0
        self.spent_usd = 0.0
        self.last_model = ""
        self.mismatches = 0

    def _same_model(self) -> bool:
        """Провайдер может ответить другой сборкой: это надо видеть, а не гадать."""
        served = self.last_model.split("/")[-1].strip().lower()
        expected = self.model.split("/")[-1].strip().lower()
        return not served or served == expected

    @property
    def enabled(self) -> bool:
        return bool(os.environ.get(self.key_env, "")) and self.max_per_cycle > 0

    def _inline(self, image_url: str) -> str:
        """Скачивает картинку в память и отдаёт data URL.

        Провайдер не всегда может сам забрать файл с чужого CDN: в ответе
        приходит 400 «Failed to download image». Поэтому байты забираем сами,
        но **на диск не пишем** — только в память и сразу в base64.
        """
        request = urllib.request.Request(
            image_url,
            headers={
                "User-Agent": USER_AGENT,
                "Referer": "https://www.avito.ru/",
                "Accept": "image/*",
            },
        )
        with urllib.request.urlopen(request, timeout=self.timeout_sec) as response:
            payload = response.read(MAX_IMAGE_BYTES)
        if not payload:
            raise OSError("пустая картинка")
        return f"data:{_mime(payload)};base64,{base64.b64encode(payload).decode('ascii')}"

    def _body(self, image_url: str) -> bytes:
        return json.dumps(
            {
                "model": self.model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": self.prompt},
                            {"type": "image_url", "image_url": {"url": self._inline(image_url)}},
                        ],
                    }
                ],
                "max_tokens": self.max_tokens,
                "temperature": 0,
            }
        ).encode("utf-8")

    def _raw(self, body: bytes) -> dict:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {os.environ.get(self.key_env, '')}",
            "Accept": "application/json",
            # Cloudflare у шлюза отвечает 403 (код 1010) на запросы без
            # браузерной подписи клиента, поэтому заголовок обязателен.
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
            ),
        }
        if self.session_header and self.session_id:
            headers[self.session_header] = self.session_id
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            method="POST",
            headers=headers,
        )
        with urllib.request.urlopen(request, timeout=self.timeout_sec) as response:
            return json.loads(response.read().decode("utf-8", "replace"))

    def read(self, image_url: str) -> dict:
        """Один вызов модели. Ошибки не бросаются наружу: карточка важнее."""
        if not self.enabled or self.calls >= self.max_per_cycle:
            return {}
        self.calls += 1
        try:
            answer = self._raw(self._body(image_url))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
            self.errors += 1
            return {}
        except json.JSONDecodeError:
            self.errors += 1
            return {}
        usage = answer.get("usage") or {}
        self.last_model = str(answer.get("model") or "")
        if not self._same_model():
            self.mismatches += 1
        self.spent_usd += round(
            float(usage.get("prompt_tokens") or 0) / 1_000_000 * self.price_input
            + float(usage.get("completion_tokens") or 0) / 1_000_000 * self.price_output,
            8,
        )
        choices = answer.get("choices") or []
        if not choices:
            return {}
        return parse_answer(str((choices[0].get("message") or {}).get("content") or ""))

    def read_offer(self, offer: Offer) -> list[str]:
        """Читает до `max_images` фото карточки, возвращает конфликты."""
        conflicts: list[str] = []
        images = list(offer.images or [])
        if offer.image and offer.image not in images:
            images.insert(0, offer.image)
        for url in images[: self.max_images]:
            facts = self.read(url)
            if not facts or facts.get("kind") in (None, "photo", "other"):
                continue
            # Если пришла другая сборка модели, доверие к её чтению ниже.
            confidence = 0.85 if self._same_model() else 0.7
            conflicts.extend(merge(offer, facts, f"photo:{url}", confidence))
        return conflicts


def build_reader(cfg: Optional[dict]) -> Optional[PhotoReader]:
    cfg = cfg or {}
    if not cfg.get("enabled", False):
        return None
    reader = PhotoReader(cfg)
    return reader if reader.enabled else None
