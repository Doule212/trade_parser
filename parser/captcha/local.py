"""Локальный решатель картинок: OCR на своём железе с голосованием вариантов.

Текстовые капчи (в том числе собственная капча Авито) — это картинка с
искажённым текстом. `ddddocr` держит готовую onnx-модель, работает на CPU,
без сети и без денег за каждый ход.

Один прогон по сырой картинке ошибается на шуме, поэтому картинка готовится
несколькими способами (`preprocess.py`), а ответ выбирается голосованием.
Расхождение вариантов — это и есть оценка уверенности: если модель видит
буквы, они читаются на всех видах одинаково.
"""

import asyncio
import base64
import importlib.util
from typing import Optional

from .base import CaptchaError, Challenge, Solution
from .preprocess import variants


class LocalImageSolver:
    name = "local"

    def __init__(self, cfg: Optional[dict] = None):
        cfg = cfg or {}
        self.model_path = str(cfg.get("model_path") or "").strip()
        self.charset_path = str(cfg.get("charset_path") or "").strip()
        self.use_gpu = bool(cfg.get("use_gpu", False))
        self.case = str(cfg.get("case") or "as_is").strip().lower()
        self.model = str(cfg.get("model") or "default").strip().lower()
        self.variant_limit = max(1, int(cfg.get("variants", 2)))
        self.target_side = int(cfg.get("target_side", 300))
        self._ocr = None

    @staticmethod
    def installed() -> bool:
        return importlib.util.find_spec("ddddocr") is not None

    def _load(self):
        if self._ocr is not None:
            return self._ocr
        try:
            import ddddocr
        except ImportError as exc:
            raise CaptchaError("ddddocr не установлен: pip install ddddocr") from exc

        # Сигнатура ddddocr 1.6: (ocr, det, old, beta, use_gpu, device_id,
        # show_ad, import_onnx_path, charsets_path). Имя ключа в конфиге
        # оставлено привычным, наружу уходит как есть, без догадок.
        if self.model not in ("default", "beta", "old"):
            raise CaptchaError(f"неизвестная модель OCR: {self.model} (default | beta | old)")
        options: dict = {"show_ad": False}
        if self.use_gpu:
            options["use_gpu"] = True
        if self.model == "beta":
            options["beta"] = True
        elif self.model == "old":
            options["old"] = True
        if self.model_path:
            options["import_onnx_path"] = self.model_path
            if self.charset_path:
                options["charsets_path"] = self.charset_path
        try:
            self._ocr = ddddocr.DdddOcr(**options)
        except TypeError as exc:
            raise CaptchaError(f"API ddddocr не совпало с ожидаемым: {exc}") from exc
        except Exception as exc:
            raise CaptchaError(f"модель OCR не загрузилась: {exc}") from exc
        return self._ocr

    def supports(self, challenge: Challenge) -> bool:
        return challenge.kind == "image" and bool(challenge.image_b64) and self.installed()

    @staticmethod
    def vote(texts: list[str]) -> tuple[str, float]:
        """Берёт ответ первого варианта и считает, сколько вариантов с ним согласны.

        Первый вариант — самый точный по замеру, поэтому он решает, а не
        большинство: два слабых варианта не должны перебивать сильный.
        Регистр при сравнении не учитывается, иначе согласие ломается на ровном
        месте.
        """
        if not texts:
            raise CaptchaError("нет результатов OCR")
        base = texts[0]
        agree = sum(1 for text in texts if text.lower() == base.lower())
        return base, round(agree / len(texts), 2)

    async def solve(self, challenge: Challenge) -> Solution:
        if not challenge.image_b64:
            raise CaptchaError("картинка проверки не получена")
        ocr = self._load()
        try:
            payload = base64.b64decode(challenge.image_b64)
        except (ValueError, TypeError) as exc:
            raise CaptchaError(f"картинка повреждена: {exc}") from exc

        images = variants(payload, self.variant_limit, self.target_side) or [payload]
        texts: list[str] = []
        errors = 0
        for image in images:
            try:
                value = await asyncio.to_thread(ocr.classification, image)
            except Exception:
                errors += 1
                continue
            value = (value or "").strip()
            if value:
                texts.append(value)

        if not texts:
            raise CaptchaError(f"OCR не дал результата (вариантов: {len(images)}, ошибок: {errors})")

        token, confidence = self.vote(texts)
        if self.case == "upper":
            token = token.upper()
        elif self.case == "lower":
            token = token.lower()
        return Solution(token, challenge.kind, self.name, 0.0, confidence)
