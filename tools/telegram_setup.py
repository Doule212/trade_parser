"""Привязка Telegram: находит chat_id и прописывает его в config.yaml.

Порядок: открыть бота, нажать /start, затем запустить этот скрипт.
Токен берётся из переменной окружения TRADE_BOT_TOKEN (в файл не попадает).
"""

import json
import os
import pathlib
import re
import sys
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config.yaml"


def api(token: str, method: str) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    with urllib.request.urlopen(url, timeout=25) as response:
        return json.loads(response.read().decode("utf-8"))


def patch_config(text: str, chat_id: int) -> str:
    """Правит только блок notifications, не трогая channel браузера."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip() == "notifications:"), None)
    if start is None:
        raise SystemExit("в config.yaml нет блока notifications")
    for i in range(start + 1, len(lines)):
        line = lines[i]
        if line.strip() and not line.startswith((" ", "\t")):
            break
        if re.match(r"^\s*channel:\s*", line):
            lines[i] = re.sub(r"(^\s*channel:\s*).*$", r"\1telegram", line)
        elif re.match(r"^\s*chat_id:\s*", line):
            lines[i] = re.sub(r'(^\s*chat_id:\s*).*$', f'\\1"{chat_id}"', line)
    return "\n".join(lines) + "\n"


def main() -> int:
    token = os.environ.get("TRADE_BOT_TOKEN", "")
    if not token:
        print("нет TRADE_BOT_TOKEN в окружении")
        return 2

    me = api(token, "getMe")
    if not me.get("ok"):
        print("токен не принят Telegram")
        return 2
    print(f"бот: @{me['result']['username']}")

    updates = api(token, "getUpdates")
    chats: dict[int, str] = {}
    for update in updates.get("result") or []:
        message = update.get("message") or update.get("edited_message") or {}
        chat = message.get("chat") or {}
        if chat.get("id"):
            name = chat.get("username") or chat.get("first_name") or chat.get("title") or "?"
            chats[int(chat["id"])] = str(name)

    if not chats:
        print(f"сообщений нет. Открой https://t.me/{me['result']['username']} и нажми Start, затем повтори.")
        return 1

    chat_id, name = list(chats.items())[-1]
    print(f"чат: {name} (id={chat_id})")

    text = CONFIG.read_text(encoding="utf-8")
    CONFIG.write_text(patch_config(text, chat_id), encoding="utf-8")

    body = urllib.parse.urlencode(
        {"chat_id": chat_id, "text": "trade_parser на связи: уведомления подключены."}
    ).encode("utf-8")
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=body, method="POST"
    )
    with urllib.request.urlopen(request, timeout=25) as response:
        sent = json.loads(response.read().decode("utf-8"))
    if not sent.get("ok"):
        print("сообщение не ушло")
        return 1

    print("готово: channel=telegram, chat_id записан, тестовое сообщение отправлено")
    return 0


if __name__ == "__main__":
    sys.exit(main())
