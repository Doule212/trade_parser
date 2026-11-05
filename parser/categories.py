"""Категории техники: определение, набор характеристик, ключ варианта.

Ключ варианта — то, по чему считаются аналоги. У ноутбука это связка
бренд-модель-процессор-память-диск, у телефона — модель-накопитель-память,
у телевизора — диагональ-разрешение-матрица. Пока категории не разделены,
телефон попадает в группу ноутбуков и медиана считается по чужим полям.

Ключ ноутбука намеренно оставлен в прежнем формате: база и история рынка
уже накоплены, менять формат ради красоты — терять данные.
"""

import re
from typing import Optional

LAPTOP = "laptop"
PHONE = "phone"
TABLET = "tablet"
CONSOLE = "console"
GAME = "game"
TV = "tv"
MONITOR = "monitor"
AUDIO = "audio"
CAMERA = "camera"
WATCH = "watch"
PRINTER = "printer"
NETWORK = "network"
DESKTOP = "desktop"
PERIPHERAL = "peripheral"
GPU = "gpu"
CPU = "cpu"
RAM = "ram"
SSD = "ssd"
MOTHERBOARD = "motherboard"
OTHER = "other"

ALL = (LAPTOP, PHONE, TABLET, CONSOLE, GAME, TV, MONITOR, AUDIO, CAMERA, WATCH,
       PRINTER, NETWORK, DESKTOP, PERIPHERAL, GPU, CPU, RAM, SSD, MOTHERBOARD)

# Порядок проверки важен: в заголовке ноутбука встречаются процессор, SSD и
# слово «видеокарта». Сначала крупные устройства, потом комплектующие.
# Сначала проверяется заголовок, и только потом описание (detect_category).
MARKERS = (
    (LAPTOP, ("ноутбук", "ноут ", "ноутбуки", "macbook", "лэптоп", "ультрабук", "нетбук")),
    (TABLET, ("планшет", "ipad", "айпад", "galaxy tab", "tab s")),
    (PHONE, ("смартфон", "телефон", "iphone", "айфон", "redmi", "poco", "galaxy s",
             "galaxy a", "pixel ", "oneplus", "realme", "nothing phone", "meizu")),
    # Железо раньше софта: «PS4 + 196 игры» — приставка. Софт ловится
    # сильными маркерами (ключ, подписка, аккаунт, GTA), а не словом «игра».
    (CONSOLE, ("playstation", "ps4", "ps5", "xbox", "nintendo", "steam deck",
               "игровая приставка", "игровые приставки")),
    (GAME, ("ключ", "подписка", "ps plus", "psn", "game pass", "аккаунт",
            "цифров", "gta")),
    # Монитор раньше телевизора: «монитор OLED» — не телевизор.
    (MONITOR, ("монитор",)),
    (TV, ("телевизор", "телевизоры", "smart tv")),
    (CAMERA, ("фотоаппарат", "фотокамера", "зеркальн", "беззеркальн", "объектив")),
    (AUDIO, ("наушники", "гарнитура", "airpods", "колонка", "акустика", "саундбар",
             "усилитель", "ресивер")),
    (WATCH, ("смарт-час", "умные часы", "наручные часы", "apple watch", "galaxy watch",
             "mi band", "фитнес-браслет", "huawei watch")),
    (PRINTER, ("принтер", "мфу", "сканер", "плоттер")),
    (NETWORK, ("роутер", "маршрутизатор", "mesh", "wi-fi", "wifi", "коммутатор",
               "свитч", "точка доступа")),
    (DESKTOP, ("системный блок", "настольный компьютер", "игровой пк", "игровой компьютер",
               "сборка пк", "компьютер ") ),
    (MOTHERBOARD, ("материнская плата", "материнка", "мат. плата", "матплата")),
    (GPU, ("видеокарта", "видео карта", "графическая карта",
           "geforce", "radeon rx", "nvidia gtx", "nvidia rtx")),
    # Голые «ssd», «ddr4», «m.2» встречаются в заголовках ноутбуков, поэтому
    # в маркерах только явные формы: иначе ноутбук уедет в категорию дисков.
    (RAM, ("оперативная память", "озу ", "модуль памяти", "планка памяти", "память ddr")),
    (SSD, ("накопитель", "nvme", "твердотельный", "ssd диск", "ssd-диск", "ssd m.2")),
    (CPU, ("процессор",)),
    (PERIPHERAL, ("клавиатура", "мышь", "мышка", "геймпад", "джойстик", "веб-камера",
                  "микрофон", "коврик")),
)

LABELS = {
    LAPTOP: "ноутбук",
    PHONE: "смартфон",
    TABLET: "планшет",
    CONSOLE: "приставка",
    GAME: "игра",
    TV: "телевизор",
    MONITOR: "монитор",
    AUDIO: "аудио",
    CAMERA: "фототехника",
    WATCH: "часы",
    PRINTER: "оргтехника",
    NETWORK: "сетевое",
    DESKTOP: "настольный ПК",
    PERIPHERAL: "периферия",
    GPU: "видеокарта",
    CPU: "процессор",
    RAM: "оперативная память",
    SSD: "накопитель",
    MOTHERBOARD: "материнская плата",
    OTHER: "без категории",
}


SOFTWARE_MARKERS = ("ключ", "подписка", "ps plus", "psn", "game pass",
                    "аккаунт", "цифров", "gta", "пополнен", "ea play",
                    "call of duty", "fifa", "fc 2", "spider", "god of war",
                    "minecraft", "fortnite", "resident evil", "покупка игр")
GAME_WORD_RE = re.compile(r"\bигр(а|ы|е|у|ой|ам|ами|ах)?\b", re.IGNORECASE)
CONSOLE_HARDWARE_RE = re.compile(
    r"playstation|ps\s*[345]|xbox|nintendo|switch|steam deck", re.IGNORECASE
)
CONSOLE_BUNDLE_RE = re.compile(r"\+\s*\d*\s*игр|с играми|прошит", re.IGNORECASE)


def _title_category(title: str) -> Optional[str]:
    """Категория по заголовку: сначала софт, потом железо с играми."""
    low = title.lower()
    if any(word in low for word in SOFTWARE_MARKERS):
        return GAME
    if CONSOLE_HARDWARE_RE.search(low) and CONSOLE_BUNDLE_RE.search(low):
        return CONSOLE
    if GAME_WORD_RE.search(low):
        return GAME
    return None


def detect_category(*texts: Optional[str]) -> Optional[str]:
    """Категория по тексту карточки. None — признаков нет, решает профиль.

    Заголовок проверяется отдельно и первым: описание часто упоминает чужие
    товары («в комплекте наушники»), и по нему категория уезжает.
    """
    title_blob = (texts[0] or "").lower() if texts else ""
    if title_blob.strip():
        special = _title_category(title_blob)
        if special:
            return special
        for category, words in MARKERS:
            if any(word in title_blob for word in words):
                return category
    blob = " ".join(text for text in texts if text).lower()
    if not blob.strip():
        return None
    for category, words in MARKERS:
        if any(word in blob for word in words):
            return category
    return None


def _part(specs: dict, key: str, default: str = "-") -> str:
    item = specs.get(key)
    return item.value.lower() if item else default


def build_variant_key(category: Optional[str], specs: dict) -> str:
    """Ключ группы аналогов. Пустые поля остаются прочерком, а не нулём."""
    if category in (None, LAPTOP, OTHER):
        return (
            f"{_part(specs, 'brand')}|{_part(specs, 'model')}|{_part(specs, 'cpu')}"
            f"|{_part(specs, 'ram_gb')}|{_part(specs, 'storage_gb')}"
        )
    if category == PHONE:
        return (f"phone|{_part(specs, 'brand')}|{_part(specs, 'model')}"
                f"|{_part(specs, 'storage_gb')}|{_part(specs, 'ram_gb')}")
    if category == TABLET:
        return (f"tablet|{_part(specs, 'brand')}|{_part(specs, 'model')}"
                f"|{_part(specs, 'storage_gb')}|{_part(specs, 'screen_in')}")
    if category == CONSOLE:
        return f"console|{_part(specs, 'brand')}|{_part(specs, 'model')}|{_part(specs, 'storage_gb')}"
    if category == GAME:
        return f"game|{_part(specs, 'model')}"
    if category == TV:
        return (f"tv|{_part(specs, 'brand')}|{_part(specs, 'screen_in')}"
                f"|{_part(specs, 'resolution')}|{_part(specs, 'panel')}")
    if category == AUDIO:
        return (f"audio|{_part(specs, 'brand')}|{_part(specs, 'model')}"
                f"|{_part(specs, 'audio_type')}")
    if category == CAMERA:
        return (f"camera|{_part(specs, 'brand')}|{_part(specs, 'model')}"
                f"|{_part(specs, 'mount')}")
    if category == WATCH:
        return (f"watch|{_part(specs, 'brand')}|{_part(specs, 'model')}"
                f"|{_part(specs, 'size_mm')}")
    if category == PRINTER:
        return (f"printer|{_part(specs, 'brand')}|{_part(specs, 'model')}"
                f"|{_part(specs, 'printer_type')}")
    if category == NETWORK:
        return (f"network|{_part(specs, 'brand')}|{_part(specs, 'model')}"
                f"|{_part(specs, 'wifi')}")
    if category == DESKTOP:
        return (f"desktop|{_part(specs, 'cpu')}|{_part(specs, 'gpu_model')}"
                f"|{_part(specs, 'ram_gb')}|{_part(specs, 'storage_gb')}")
    if category == PERIPHERAL:
        return (f"peripheral|{_part(specs, 'brand')}|{_part(specs, 'model')}"
                f"|{_part(specs, 'peripheral_type')}")
    if category == GPU:
        return f"gpu|{_part(specs, 'brand')}|{_part(specs, 'gpu_model')}|{_part(specs, 'vram_gb')}"
    if category == MONITOR:
        return (
            f"monitor|{_part(specs, 'brand')}|{_part(specs, 'screen_in')}"
            f"|{_part(specs, 'resolution')}|{_part(specs, 'refresh_hz')}"
        )
    if category == CPU:
        return f"cpu|{_part(specs, 'cpu')}"
    if category == RAM:
        return f"ram|{_part(specs, 'ram_type')}|{_part(specs, 'ram_gb')}|{_part(specs, 'ram_mhz')}"
    if category == SSD:
        return f"ssd|{_part(specs, 'storage_gb')}|{_part(specs, 'ssd_interface')}"
    if category == MOTHERBOARD:
        return f"mb|{_part(specs, 'socket')}|{_part(specs, 'chipset')}"
    return f"other|{_part(specs, 'brand')}|{_part(specs, 'model')}"


CRITICAL = {
    LAPTOP: ("cpu", "ram_gb", "storage_gb"),
    PHONE: ("model", "storage_gb"),
    TABLET: ("model", "storage_gb"),
    CONSOLE: ("model",),
    TV: ("screen_in", "resolution"),
    AUDIO: ("model",),
    CAMERA: ("model",),
    WATCH: ("model",),
    PRINTER: ("model",),
    NETWORK: ("model",),
    DESKTOP: ("cpu", "ram_gb", "storage_gb"),
    PERIPHERAL: ("model",),
    GPU: ("gpu_model", "vram_gb"),
    MONITOR: ("screen_in", "resolution"),
    CPU: ("cpu",),
    RAM: ("ram_gb",),
    SSD: ("storage_gb",),
    MOTHERBOARD: ("socket",),
}

FIELD_LABELS = {
    "cpu": "процессор",
    "ram_gb": "объём ОЗУ",
    "storage_gb": "накопитель",
    "model": "модель",
    "gpu_model": "модель видеокарты",
    "vram_gb": "объём видеопамяти",
    "screen_in": "диагональ экрана",
    "resolution": "разрешение",
    "refresh_hz": "герцовка",
    "panel": "матрица",
    "audio_type": "тип аудио",
    "mount": "байонет",
    "size_mm": "размер корпуса",
    "printer_type": "тип печати",
    "wifi": "Wi-Fi",
    "peripheral_type": "тип устройства",
    "socket": "сокет",
    "chipset": "чипсет",
    "ram_type": "тип памяти",
    "ram_mhz": "частота памяти",
    "ssd_interface": "интерфейс накопителя",
}


def missing_critical(category: Optional[str], specs: dict) -> list[str]:
    return [key for key in CRITICAL.get(category or LAPTOP, ()) if key not in specs]
