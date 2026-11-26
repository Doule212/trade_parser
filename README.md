# trade_parser

Парсер маркетплейсов на Python: собирает выдачу и карточки товаров, раскладывает по категориям,
считает экономику и присылает выгодные позиции в Telegram.

## Что делает

- **5 площадок**: Авито, DNS, Яндекс Маркет, Wildberries, Ozon
- **19 категорий техники** — от ноутбуков и видеокарт до бытовой техники
- **Deep-read карточек**: характеристики, состояние, продавец, описание
- **Экономика**: цена, аналоги, комиссия, маржа, окупаемость
- **SQLite** со схемой и миграциями, дедупликация объявлений
- **Telegram-уведомления** о позициях, которые проходят порог
- **131 тестов** на unittest

## Стек

`Python 3.12` · `Playwright` · `BeautifulSoup` · `SQLite` · `PyYAML` · `asyncio` · `ddddocr`

## Установка

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
```

Скопируйте `config.yaml` в `config.local.yaml` и укажите свои параметры.
Токен Telegram-бота берётся из переменной окружения `TRADE_BOT_TOKEN`, в конфиге его нет.

## Запуск

```bash
python -m parser scan --source avito --pages 1 --json
python -m parser report --top 20
python -m parser serve --once
```

Полный список команд:

```bash
python -m parser --help
```

## Тесты

```bash
python -m unittest discover -s tests -v
```

## Структура

```
parser/
  adapters/      # адаптеры площадок: avito, dns_util, generic catalog
  captcha/       # детект и локальное решение капчи
  categories.py  # 19 категорий и ключи вариантов
  evaluate.py    # аналоги, экономика, скоринг
  store.py       # SQLite: схема, миграции, дедупликация
  pipeline.py    # проход по источникам
  notify.py      # Telegram
  cli.py         # команды
tests/           # 131 тестов
fixtures/        # HTML-фикстуры для офлайн-тестов
config.yaml      # профили, пороги, селекторы
```

## Ограничения

Проект учебно-практический: селекторы площадок меняются, часть источников может требовать
авторизацию или показывать капчу. Для локального запуска используйте `--fixture` — тесты и
разбор карточек работают офлайн.

Капча: локальный OCR берёт простые картинки, аудио-челлендж не сделан, сервисный солвер
требует ключ. Заметки по площадкам лежат в `docs/notes.md`.
