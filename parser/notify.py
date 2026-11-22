"""Уведомления о находках и падениях цены.

Канал задаётся конфигом: консоль (по умолчанию) или Telegram. Повторная
отправка блокируется уникальным ключом (offer, тип, цена) в базе — ТЗ §199.
"""

import html
import json
import os
import urllib.parse
import urllib.request
from typing import Iterable, Optional, Protocol

from .evaluate import D
from .models import Evaluation
from .store import Store


class Sender(Protocol):
    def send(self, text: str) -> bool: ...


class ConsoleSender:
    def send(self, text: str) -> bool:
        print("\n" + text + "\n")
        return True


class TelegramSender:
    def __init__(self, token: str, chat_id: str, timeout: int = 20, proxy: Optional[str] = None):
        self.token = token
        self.chat_id = chat_id
        self.timeout = timeout
        # Bot API часто недоступен напрямую (блокировка на уровне TLS).
        # Прокси задаётся только для Telegram, чтобы сбор при этом шёл напрямую.
        self.proxy = proxy or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""

    def _opener(self):
        if self.proxy:
            return urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy})
            )
        return urllib.request.build_opener()

    def _post(self, method: str, fields: dict) -> bool:
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        body = urllib.parse.urlencode(fields).encode("utf-8")
        request = urllib.request.Request(url, data=body, method="POST")
        try:
            with self._opener().open(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8") or "{}")
            return bool(payload.get("ok"))
        except Exception:
            return False

    def send(self, text: str) -> bool:
        return self._post(
            "sendMessage",
            {
                "chat_id": self.chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            },
        )

    def send_photo(self, photo: str, caption: str) -> bool:
        # Потолок подписи у Telegram — 1024 символа, дальше API отказывает.
        return self._post(
            "sendPhoto",
            {
                "chat_id": self.chat_id,
                "photo": photo,
                "caption": caption[:1024],
                "parse_mode": "HTML",
            },
        )


def build_sender(cfg: dict) -> Sender:
    channel = str(cfg.get("channel") or "console").lower()
    if channel == "telegram":
        tg = cfg.get("telegram") or {}
        token = os.environ.get(str(tg.get("token_env") or "TRADE_BOT_TOKEN"), "")
        chat_id = str(tg.get("chat_id") or "")
        if token and chat_id:
            return TelegramSender(
                token, chat_id, timeout=int(tg.get("timeout_sec", 20)), proxy=tg.get("proxy") or None
            )
        print("telegram не настроен (нет токена или chat_id), уведомления идут в консоль")
    return ConsoleSender()


def _money(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{int(round(value)):,}".replace(",", " ") + " ₽"


def format_find(evaluation: Evaluation, kind: str = "находка") -> str:
    offer = evaluation.offer
    lines = [
        f"<b>[{kind}]</b> {html.escape(offer.title)}",
        f"Цена: {_money(offer.price)} | продажа: {_money(evaluation.expected_sale)}"
        f" | прибыль: {_money(evaluation.profit)} | маржа: {evaluation.margin_pct or 0:.1f}%",
        f"Балл: {evaluation.score if evaluation.score is not None else '—'}/100"
        f" | уверенность: {evaluation.confidence}/100"
        f" | аналогов: {evaluation.stats.n if evaluation.stats else 0}",
    ]
    if evaluation.missing:
        lines.append(f"Нет данных: {html.escape(', '.join(evaluation.missing))}")
    if offer.url:
        lines.append(html.escape(offer.url))
    return "\n".join(lines)


def format_drop(evaluation: Evaluation, old_price: int, new_price: int) -> str:
    offer = evaluation.offer
    drop = (old_price - new_price) / old_price * 100 if old_price else 0
    return "\n".join(
        [
            f"<b>[цена упала]</b> {html.escape(offer.title)}",
            f"Было: {_money(old_price)} → стало: {_money(new_price)} (−{drop:.0f}%)",
            f"Прибыль по текущей медиане: {_money(evaluation.profit)}"
            f" | уверенность: {evaluation.confidence}/100",
            html.escape(offer.url) if offer.url else "",
        ]
    ).strip()


class Notifier:
    def __init__(self, config, store: Store, sender: Optional[Sender] = None):
        self.config = config
        self.cfg = config.get("notifications") or {}
        self.store = store
        self.sender = sender if sender is not None else build_sender(self.cfg)
        self.enabled = bool(self.cfg.get("enabled", True))
        self.min_verdict = str(self.cfg.get("min_verdict") or "buy")
        self.min_confidence = int(self.cfg.get("min_confidence", 55))
        self.min_profit = float(self.cfg.get("min_profit_rub", 0))
        self.drop_pct = float(self.cfg.get("price_drop_pct", 10))

    def notify_text(self, text: str) -> bool:
        """Служебное сообщение: пауза источника, снятие паузы, ошибка цикла."""
        if not self.enabled:
            return False
        if self.sender.send(text):
            self.store.log_event("notified_text", payload={"text": text[:160]})
            return True
        return False

    def _deliver(self, text: str, image: Optional[str] = None) -> bool:
        """Фото с подписью, если у карточки есть картинка и канал это умеет."""
        if image and hasattr(self.sender, "send_photo"):
            if self.sender.send_photo(image, text[:1024]):
                return True
        return self.sender.send(text)

    def _is_find(self, evaluation: Evaluation, profile: Optional[dict] = None) -> bool:
        profile = profile or {}
        min_confidence = int(profile.get("min_confidence", self.min_confidence))
        min_profit = float(profile.get("min_profit_rub", self.min_profit))
        if evaluation.verdict != self.min_verdict:
            return False
        if evaluation.confidence < min_confidence:
            return False
        if evaluation.profit is None or evaluation.profit < min_profit:
            return False
        return True

    def _price_drop(self, evaluation: Evaluation) -> Optional[tuple[int, int]]:
        offer = evaluation.offer
        if offer.db_id is None or not offer.price:
            return None
        points = self.store.price_points(offer.db_id, limit=10)
        if len(points) < 2:
            return None
        # Снимок пишется только при изменении, поэтому points[1] — предыдущее
        # наблюдение, а не максимум истории. Падение считается от него.
        previous = points[1]
        if previous <= offer.price:
            return None
        delta = (previous - offer.price) / previous * 100
        if delta < self.drop_pct:
            return None
        return previous, int(offer.price)

    def dispatch(self, evaluations: Iterable[Evaluation], profile: Optional[dict] = None) -> int:
        if not self.enabled:
            return 0
        sent = 0
        for evaluation in evaluations:
            offer = evaluation.offer
            if offer.is_own or offer.db_id is None:
                continue
            if self._is_find(evaluation, profile):
                if self.store.was_notified(offer.db_id, "find", offer.price):
                    continue
                text = format_find(evaluation)
                if self._deliver(text, offer.image):
                    self.store.mark_notified(offer.db_id, "find", offer.price, "notify")
                    self.store.log_event("notified", offer.db_id, {"kind": "find", "price": offer.price})
                    sent += 1
                continue

            drop = self._price_drop(evaluation)
            if drop is None:
                continue
            old, new = drop
            if self.store.was_notified(offer.db_id, "drop", new):
                continue
            if self._deliver(format_drop(evaluation, old, new), offer.image):
                self.store.mark_notified(offer.db_id, "drop", new, "notify")
                self.store.log_event("notified", offer.db_id, {"kind": "drop", "old": old, "new": new})
                sent += 1
        return sent
