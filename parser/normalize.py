"""Нормализация ноутбуков.

Каждая извлечённая характеристика хранит происхождение: поле страницы, фрагмент
описания или справочник (ТЗ §85). Если данных нет — характеристики нет;
выдуманное значение запрещено (ТЗ §278).
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

from .models import Offer, Spec
from .categories import (
    AUDIO,
    CAMERA,
    CONSOLE,
    CPU,
    DESKTOP,
    GPU,
    LAPTOP,
    MONITOR,
    MOTHERBOARD,
    NETWORK,
    OTHER,
    PERIPHERAL,
    PHONE,
    PRINTER,
    RAM,
    SSD,
    TABLET,
    TV,
    WATCH,
    build_variant_key as variant_key_for,
    detect_category,
)

# --- процессор -------------------------------------------------------------

CPU_RE = re.compile(
    r"(?:Intel\s+)?Core\s+(?P<intel>i[3579])[\s-]*(?P<intel_model>\d{3,5}(?:[A-Z]{1,2}\d?)?)"
    r"|(?P<intel_short>\bi[3579][\s-]\d{3,5}(?:[A-Z]{1,2}\d?)?\b)"
    r"|Ryzen\s+(?P<amd_series>[3579])\s+(?P<amd_model>\d{4}[A-Z]{0,3})"
    r"|Apple\s+(?P<apple>M[1-9](?:\s+(?:Pro|Max|Ultra))?)",
    re.IGNORECASE,
)

GPU_RE = re.compile(
    r"(?:NVIDIA\s+)?GeForce\s+(?P<gf>RTX|GTX|MX)\s*(\d{3,4})\s*(?:Ti|Super)?"
    r"|(?P<rtx>RTX|GTX)\s*(?P<rtx_num>\d{3,4})\s*(?:Ti|Super)?"
    r"|Radeon\s+(?P<radeon>RX\s*\d{3,4}[A-Z]?|Vega\s*\d*)"
    r"|Intel\s+(?:Iris\s+)?(?:Xe|UHD)",
    re.IGNORECASE,
)

# --- память и накопитель ---------------------------------------------------

GB_RE = re.compile(r"(?P<num>\d{1,4})\s*(?P<unit>ГБ|Гб|GB|Gb|gb)(?P<tail>[^/,;|]{0,12})", re.IGNORECASE)
TB_RE = re.compile(r"(?P<num>\d+(?:[.,]\d+)?)\s*(?P<unit>ТБ|TB|Tb)", re.IGNORECASE)
SLASH_RE = re.compile(r"(?P<ram>\d{1,2})\s*/\s*(?P<disk>\d{3,4})")

STORAGE_WORDS = ("ssd", "hdd", "nvme", "emmc", "m.2", "флеш")

# --- экран и батарея -------------------------------------------------------

SCREEN_RE = re.compile(r"(?P<size>\d{2}(?:[.,]\d)?)\s*(?:\"|”|″|''|дюйм)", re.IGNORECASE)
BATTERY_RE = re.compile(
    r"(?:батаре[яй]|аккумулятор|battery)[^%\n]{0,30}?(?P<pct>\d{1,3})\s*%",
    re.IGNORECASE,
)
CYCLES_RE = re.compile(r"(?:цикл\w*)[^\d\n]{0,12}(?P<n>\d{1,5})", re.IGNORECASE)

BRANDS = (
    "apple", "macbook", "asus", "acer", "lenovo", "hp", "dell", "msi", "xiaomi",
    "huawei", "honor", "samsung", "toshiba", "sony", "fujitsu", "gigabyte",
    "razer", "microsoft", "alienware", "tecnо", "tecno", "infinix", "chuwi",
    "irbis", "digma", "haier", "maibenben", "thunderobot",
    # мониторы и комплектующие
    "aoc", "benq", "iiyama", "philips", "lg", "nec", "viewsonic", "palit",
    "sapphire", "gainward", "inno3d", "powercolor", "xfx", "evga", "zotac",
    "colorful", "pny", "seagate", "kingston", "crucial", "wd", "adata",
    "gskill", "corsair", "patriot", "teamgroup", "asrock", "biostar",
    # живые заголовки из выдачи 24.11.2026: бренд без этих слов терялся
    "valve", "framework", "system76", "tuxedo", "cisco", "panasonic",
    "packard", "compaq", "prestigio", "ibm",
    # телефоны, планшеты, консоли, аудио, фото, сети, оргтехника
    "iphone", "ipad", "airpods", "redmi", "poco", "oneplus", "realme", "oppo",
    "vivo", "nothing", "motorola", "nokia", "meizu", "zte", "google",
    "playstation", "xbox", "nintendo", "steam", "jbl", "bose", "sennheiser",
    "logitech", "hyperx", "steelseries", "canon", "nikon", "fujifilm",
    "gopro", "dji", "tp-link", "keenetic", "netgear", "mikrotik", "xerox",
    "kyocera", "brother", "epson",
)

# Маркеры, которые означают Apple, а не отдельный бренд.
APPLE_ALIASES = {"macbook", "iphone", "ipad", "airpods", "apple"}
# Приставки подписываются серией, а бренд — производитель.
BRAND_CANON = {
    "macbook": "Apple", "iphone": "Apple", "ipad": "Apple", "airpods": "Apple",
    "apple": "Apple", "playstation": "Sony", "xbox": "Microsoft", "nintendo": "Nintendo",
}

# Слова, которые брендом не являются: «Ноутбуки с офисов» — это не бренд.
GENERIC_WORDS = {
    "ноутбук", "ноутбуки", "ноут", "лэптоп", "ультрабук", "нетбук",
    "видеокарта", "видеокарты", "монитор", "мониторы", "компьютер",
    "системный", "блок", "пк", "игровой", "игровая", "игровые",
    "новый", "новая", "новое", "новые", "бу", "б/у", "срочно",
    "обмен", "продам", "продаю", "рабочий", "офисный",
}

# Предлоги и служебные слова, которые не могут быть моделью: «asus в Одинцово».
MODEL_STOPWORDS = {"в", "на", "с", "для", "и", "по", "от", "до", "из", "без", "под", "при"}

# --- комплектующие и мониторы ---------------------------------------------

RESOLUTION_RE = re.compile(r"(?P<w>\d{3,4})\s*[xх×]\s*(?P<h>\d{3,4})", re.IGNORECASE)
REFRESH_RE = re.compile(r"(?P<hz>\d{2,3})\s*(?:Hz|Гц|гц|hz)", re.IGNORECASE)
PANEL_RE = re.compile(r"\b(IPS|VA|TN|OLED|QLED)\b", re.IGNORECASE)
VRAM_RE = re.compile(r"(?P<gb>\d{1,2})\s*(?:ГБ|GB|Gb)\s*(?:GDDR|видеопам)", re.IGNORECASE)
VRAM_FALLBACK = {"4", "6", "8", "11", "12", "16", "24"}
SOCKET_RE = re.compile(r"\b(LGA\s?\d{3,4}|AM\d|FM\d|TR4|sTRX4)\b", re.IGNORECASE)
CHIPSET_RE = re.compile(r"\b([BZXHА]\d{3}|X\d{2}|TRX\d{2})\b", re.IGNORECASE)
RAMTYPE_RE = re.compile(r"\bDDR\s?([345])\b", re.IGNORECASE)
RAMMHZ_RE = re.compile(r"\b(2\d{3}|3\d{3}|4\d{3}|5\d{3}|6\d{3})\s*(?:MHz|МГц|мгц)", re.IGNORECASE)
IFACE_RE = re.compile(r"\b(NVMe|SATA|PCIe\s?\d(?:\.\d)?)\b", re.IGNORECASE)
WIDE_SCREEN = {"4k": "3840x2160", "full hd": "1920x1080", "qhd": "2560x1440", "2k": "2560x1440"}

CRITICAL_KEYS = ("cpu", "ram_gb", "storage_gb")


def clean_text(value: Optional[str]) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", " ", value).strip()


def detect_condition(*texts: Optional[str]) -> Optional[str]:
    blob = " ".join(t for t in texts if t).lower()
    if not blob:
        return None
    if "на запчаст" in blob or "не работает" in blob or "донор" in blob:
        return "for_parts"
    if "как нов" in blob or "идеальн" in blob:
        return "like_new"
    if re.search(r"\bнов(ый|ая|ое|ые)\b", blob) or "нов." in blob:
        return "new"
    if "б/у" in blob or re.search(r"\bбу\b", blob) or "пользовал" in blob or "used" in blob:
        return "used"
    if "износ" in blob or "потёрт" in blob or "потерт" in blob or "царапин" in blob:
        return "worn"
    return None


def intel_gen(model: str) -> Optional[int]:
    digits = re.sub(r"\D", "", model or "")
    if len(digits) >= 5:
        return int(digits[:2])
    if len(digits) == 4:
        head2 = int(digits[:2])
        if 10 <= head2 <= 19:
            return head2
        return int(digits[0])
    return None


def amd_gen(model: str) -> Optional[int]:
    digits = re.sub(r"\D", "", model or "")
    return int(digits[0]) if digits else None


def norm_cpu(cpu: str) -> str:
    t = cpu.lower().replace("core", "").replace("intel", "").strip()
    t = re.sub(r"\s*-\s*", "-", t)
    t = re.sub(r"\s+", " ", t)
    return t.replace(" ", "-")


def find_cpu(text: str) -> Optional[tuple[str, Optional[int]]]:
    m = CPU_RE.search(text or "")
    if not m:
        return None
    if m.group("intel"):
        cpu = f"i{m.group('intel')[1:]}-{m.group('intel_model')}".lower()
        return cpu, intel_gen(m.group("intel_model"))
    if m.group("intel_short"):
        raw = m.group("intel_short")
        digits = re.sub(r"\D", "", raw)
        return raw.lower().replace(" ", "-"), intel_gen(digits)
    if m.group("amd_series"):
        cpu = f"r{m.group('amd_series')}-{m.group('amd_model')}".lower()
        return cpu, amd_gen(m.group("amd_model"))
    if m.group("apple"):
        return m.group("apple").lower().replace(" ", "-"), None
    return None


def find_gpu(text: str) -> Optional[str]:
    m = GPU_RE.search(text or "")
    if not m:
        return None
    return re.sub(r"\s+", " ", m.group(0)).strip().upper()


def parse_capacity(text: str) -> tuple[Optional[int], Optional[int], Optional[str]]:
    """Возвращает (ОЗУ, накопитель, тип накопителя)."""
    ram: Optional[int] = None
    disk: Optional[int] = None
    disk_type: Optional[str] = None
    value = text or ""

    m = SLASH_RE.search(value)
    if m:
        ram = int(m.group("ram"))
        disk = int(m.group("disk"))

    for tb in TB_RE.finditer(value):
        try:
            disk = int(float(tb.group("num").replace(",", ".")) * 1024)
        except ValueError:
            continue
        disk_type = "SSD"
        break

    for gb in GB_RE.finditer(value):
        try:
            num = int(gb.group("num"))
        except ValueError:
            continue
        tail = (gb.group("tail") or "").lower()
        before = value[max(0, gb.start() - 14):gb.start()].lower()
        is_disk = (
            bool(re.match(r"^[\s,]*(ssd|hdd|nvme|emmc|m\.2)", tail.strip()))
            or any(w in tail for w in STORAGE_WORDS)
            or "ssd" in before or "hdd" in before or "nvme" in before
            or "накопител" in before
        )
        if is_disk:
            if disk is None:
                disk = num
            disk_type = disk_type or ("SSD" if "ssd" in (tail + before) or "nvme" in (tail + before) else "HDD")
        elif ram is None and num <= 128:
            ram = num

    if ram is not None and disk is not None and ram == disk:
        ram = None
    return ram, disk, disk_type


def find_screen(text: str) -> Optional[str]:
    m = SCREEN_RE.search(text or "")
    if not m:
        return None
    return m.group("size").replace(",", ".")


def find_battery(text: str) -> tuple[Optional[int], Optional[int]]:
    wear = None
    cycles = None
    m = BATTERY_RE.search(text or "")
    if m:
        value = int(m.group("pct"))
        if 0 < value <= 100:
            wear = value
    c = CYCLES_RE.search(text or "")
    if c:
        cycles = int(c.group("n"))
    return wear, cycles


def find_resolution(text: str) -> Optional[str]:
    match = RESOLUTION_RE.search(text or "")
    if match:
        return f"{match.group('w')}x{match.group('h')}"
    low = (text or "").lower()
    for key, value in WIDE_SCREEN.items():
        if key in low:
            return value
    return None


def find_refresh(text: str) -> Optional[str]:
    match = REFRESH_RE.search(text or "")
    return match.group("hz") if match else None


def find_panel(text: str) -> Optional[str]:
    match = PANEL_RE.search(text or "")
    return match.group(1).upper() if match else None


def find_gpu_model(text: str) -> Optional[str]:
    """«GeForce RTX 3060 Ti» и «rtx3060ti» дают один ключ `rtx-3060-ti`."""
    match = GPU_RE.search(text or "")
    if not match:
        return None
    cleaned = re.sub(r"[^0-9A-Za-z]+", " ", match.group(0)).strip().lower()
    tokens: list[str] = []
    for token in cleaned.split():
        if token in ("geforce", "nvidia", "amd", "radeon", "intel"):
            continue
        tokens.extend(re.findall(r"[a-z]+|\d+", token))
    return "-".join(tokens) or None


def find_storage(text: str) -> Optional[int]:
    """Объём диска в ГБ: для SSD и накопителей общего назначения."""
    tb = TB_RE.search(text or "")
    if tb:
        try:
            return int(float(tb.group("num").replace(",", ".")) * 1024)
        except ValueError:
            pass
    for gb in GB_RE.finditer(text or ""):
        try:
            value = int(gb.group("num"))
        except ValueError:
            continue
        if 32 <= value <= 4096:
            return value
    return None


def find_vram(text: str) -> Optional[str]:
    match = VRAM_RE.search(text or "")
    if match:
        return match.group("gb")
    for gb in GB_RE.finditer(text or ""):
        if gb.group("num") in VRAM_FALLBACK:
            return gb.group("num")
    return None


def find_socket(text: str) -> Optional[str]:
    match = SOCKET_RE.search(text or "")
    return re.sub(r"\s+", "", match.group(1)).upper() if match else None


def find_chipset(text: str) -> Optional[str]:
    match = CHIPSET_RE.search(text or "")
    return match.group(1).upper() if match else None


def find_ram_type(text: str) -> Optional[str]:
    match = RAMTYPE_RE.search(text or "")
    return f"ddr{match.group(1)}" if match else None


def find_ram_mhz(text: str) -> Optional[str]:
    match = RAMMHZ_RE.search(text or "")
    return match.group(1) if match else None


def find_ssd_interface(text: str) -> Optional[str]:
    match = IFACE_RE.search(text or "")
    if not match:
        return None
    return re.sub(r"\s+", "", match.group(1)).upper()


def known_brand(title: str) -> Optional[str]:
    """Бренд только из списка известных: «Монитор» брендом не считается."""
    for word in re.split(r"\s+", clean_text(title))[:4]:
        candidate = re.sub(r"[^0-9A-Za-zА-Яа-я]", "", word).lower()
        if candidate in BRANDS:
            return BRAND_CANON.get(candidate, word.strip(",.!"))
    return None


def _word_token(word: str) -> str:
    return re.sub(r"[^0-9A-Za-zА-Яа-я]", "", word).lower()


def parse_brand_model(title: str) -> tuple[Optional[str], Optional[str]]:
    words = [w for w in re.split(r"\s+", clean_text(title)) if w]
    if not words:
        return None, None
    brand = None
    index = None
    for i, word in enumerate(words[:4]):
        candidate = _word_token(word)
        if candidate in BRANDS:
            brand = BRAND_CANON.get(candidate, word.strip(",.!"))
            index = i
            break
    if brand is None:
        # Без известного бренда не выдумываем его из первого слова: «Ноутбуки
        # с офисов» — это не бренд, и такая группа хуже, чем честное «нет».
        return None, None
    model = None
    for word in words[index + 1: index + 4]:
        token = _word_token(word)
        if token in ("в", "на", "из", "от", "до", "по"):
            # Дальше идёт место, а не модель: «asus в Одинцово».
            break
        if not token or token.isdigit() or token in MODEL_STOPWORDS or token in GENERIC_WORDS:
            continue
        if len(token) < 2:
            continue
        model = word.strip(",.!")
        break
    return brand, model


DEVICE_STOPWORDS = {
    "в", "на", "с", "для", "и", "по", "от", "до", "из", "без", "под", "при",
    "новый", "новая", "новое", "бу", "б/у", "как", "идеал", "идеальное",
    "срочно", "обмен", "продам", "продаю", "комплект", "коробка", "гарантия",
    "россия", "европейка", "global", "версия", "оригинал", "байонет",
}
MODEL_SIZE_RE = re.compile(r"^\d{3,5}$")          # 128, 256, 512 — это память
CAMERA_MOUNT_RE = re.compile(
    r"\b(EF-S|EF|RF|E-mount|F-mount|Z-mount|M42|X-mount|L-mount|байонет\s*\w+)\b",
    re.IGNORECASE,
)
WATCH_MM_RE = re.compile(r"\b(?P<mm>[3-5]\d)\s*мм\b", re.IGNORECASE)
WIFI_RE = re.compile(r"\bwi-?fi\s*(?P<gen>6E|7|6|5)\b", re.IGNORECASE)
AUDIO_TYPES = (
    ("tws", ("tws", "airpods", "беспроводные наушники", "наушники беспроводные")),
    ("over_ear", ("накладные", "полноразмерные", "over-ear")),
    ("in_ear", ("внутриканальные", "вкладыши", "in-ear")),
    ("soundbar", ("саундбар",)),
    ("speaker", ("колонка", "портативная акустика", "акустика")),
    ("amp", ("усилитель", "ресивер")),
)
PRINTER_TYPES = (
    ("mfu", ("мфу", "многофункциональн")),
    ("laser", ("лазерн",)),
    ("inkjet", ("струйн",)),
    ("matrix", ("матричн",)),
    ("scanner", ("сканер",)),
)
PERIPHERAL_TYPES = (
    ("keyboard", ("клавиатура",)),
    ("mouse", ("мышь", "мышка")),
    ("gamepad", ("геймпад", "джойстик")),
    ("webcam", ("веб-камера",)),
    ("microphone", ("микрофон",)),
    ("mousepad", ("коврик",)),
)


def find_device_model(title: str, brand: Optional[str]) -> Optional[str]:
    """Модель устройства: «13 Pro Max», «Galaxy S21 Ultra», «PlayStation 5».

    В отличие от ноутбуков, здесь модель может быть числом, поэтому цифры
    разрешены — но только пока не начались объёмы памяти и характеристики.
    """
    words = [w for w in re.split(r"\s+", clean_text(title)) if w]
    if not words:
        return None
    start = 0
    if brand:
        for index, word in enumerate(words[:5]):
            token = _word_token(word)
            if token == brand.lower() or (brand == "Apple" and token in APPLE_ALIASES):
                start = index + 1
                break
    tokens: list[str] = []
    for word in words[start:start + 5]:
        token = _word_token(word)
        if not token:
            continue
        if token in DEVICE_STOPWORDS or token in MODEL_STOPWORDS:
            if tokens:
                break
            continue
        if MODEL_SIZE_RE.match(token):
            break
        if token.endswith(("гб", "gb", "тб", "tb")) or token in (
            "ssd", "hdd", "5g", "4g", "lte", "wi-fi", "wifi", "type-c", "type", "тип",
        ):
            break
        tokens.append(word.strip(",.!"))
        if len(tokens) >= 3:
            break
    return " ".join(tokens) or None


def find_ram_gb(text: str) -> Optional[int]:
    """ОЗУ устройства: «8/256» или явное «8 ГБ ОЗУ». Обычные «128 ГБ» — память."""
    match = SLASH_RE.search(text or "")
    if match:
        return int(match.group("ram"))
    for gb in GB_RE.finditer(text or ""):
        before = (text or "")[max(0, gb.start() - 16): gb.start()].lower()
        tail = (gb.group("tail") or "").lower()
        if "озу" in before or "оператив" in before or "ram" in before or "озу" in tail or "ram" in tail:
            try:
                return int(gb.group("num"))
            except ValueError:
                continue
    return None


def find_audio_type(text: str) -> Optional[str]:
    low = (text or "").lower()
    for code, words in AUDIO_TYPES:
        if any(word in low for word in words):
            return code
    return None


def find_watch_size(text: str) -> Optional[str]:
    match = WATCH_MM_RE.search(text or "")
    return match.group("mm") if match else None


def find_printer_type(text: str) -> Optional[str]:
    low = (text or "").lower()
    for code, words in PRINTER_TYPES:
        if any(word in low for word in words):
            return code
    return None


def find_peripheral_type(text: str) -> Optional[str]:
    low = (text or "").lower()
    for code, words in PERIPHERAL_TYPES:
        if any(word in low for word in words):
            return code
    return None


def find_device_storage(text: str) -> Optional[int]:
    """Память устройства: «256 ГБ», «1 ТБ» или «12/256» без единиц."""
    value = find_storage(text)
    if value:
        return value
    match = SLASH_RE.search(text or "")
    if match:
        return int(match.group("disk"))
    return None


def find_camera_mount(text: str) -> Optional[str]:
    match = CAMERA_MOUNT_RE.search(text or "")
    if not match:
        return None
    raw = match.group(1)
    if raw.lower().startswith("байонет"):
        raw = raw[len("байонет"):]
    return re.sub(r"\s+", "", raw).upper() or None


def find_wifi(text: str) -> Optional[str]:
    match = WIFI_RE.search(text or "")
    return match.group("gen").upper() if match else None


def _first_source(sources: Iterable[tuple[str, str]], *patterns) -> Optional[tuple[str, str, str]]:
    for name, text in sources:
        if not text:
            continue
        for pattern in patterns:
            match = pattern.search(text)
            if match:
                return name, match.group(0), text[max(0, match.start() - 20): match.end() + 20]
    return None


def _set(specs: dict, key: str, value, source: str, text: str, confidence: float = 0.9) -> None:
    if value not in (None, ""):
        specs.setdefault(key, Spec(key, str(value), source, confidence, text[:120]))


def _extract_laptop(specs: dict, sources: list[tuple[str, str]]) -> None:
    for name, text in sources:
        found = find_cpu(text)
        if found:
            cpu, gen = found
            specs["cpu"] = Spec("cpu", cpu, name, 0.95, text[:120])
            if gen:
                specs["cpu_gen"] = Spec("cpu_gen", str(gen), name, 0.9, text[:120])
            break

    for name, text in sources:
        gpu = find_gpu(text)
        if gpu:
            specs["gpu"] = Spec("gpu", gpu, name, 0.9, text[:120])
            break

    for name, text in sources:
        ram, disk, disk_type = parse_capacity(text)
        if ram:
            specs.setdefault("ram_gb", Spec("ram_gb", str(ram), name, 0.9, text[:120]))
        if disk:
            specs.setdefault("storage_gb", Spec("storage_gb", str(disk), name, 0.9, text[:120]))
        if disk_type:
            specs.setdefault("storage_type", Spec("storage_type", disk_type, name, 0.8, text[:120]))
        if ram and disk:
            break

    for name, text in sources:
        screen = find_screen(text)
        if screen:
            specs["screen_in"] = Spec("screen_in", screen, name, 0.9, text[:120])
            break

    for name, text in sources:
        wear, cycles = find_battery(text)
        if wear is not None:
            specs["battery_wear_pct"] = Spec("battery_wear_pct", str(wear), name, 0.85, text[:140])
        if cycles is not None:
            specs["battery_cycles"] = Spec("battery_cycles", str(cycles), name, 0.85, text[:140])
        if wear is not None or cycles is not None:
            break


def _extract_component(specs: dict, sources: list[tuple[str, str]], category: str) -> None:
    """Комплектующие и мониторы: у каждой категории свой набор полей."""
    for name, text in sources:
        if category == GPU:
            _set(specs, "gpu_model", find_gpu_model(text), name, text)
            _set(specs, "vram_gb", find_vram(text), name, text)
        elif category == MONITOR:
            _set(specs, "screen_in", find_screen(text), name, text)
            _set(specs, "resolution", find_resolution(text), name, text)
            _set(specs, "refresh_hz", find_refresh(text), name, text)
            _set(specs, "panel", find_panel(text), name, text, 0.8)
        elif category == CPU:
            found = find_cpu(text)
            if found:
                _set(specs, "cpu", found[0], name, text, 0.95)
            _set(specs, "socket", find_socket(text), name, text)
            _set(specs, "chipset", find_chipset(text), name, text, 0.8)
        elif category == RAM:
            ram, _disk, _type = parse_capacity(text)
            if ram:
                _set(specs, "ram_gb", ram, name, text)
            _set(specs, "ram_type", find_ram_type(text), name, text)
            _set(specs, "ram_mhz", find_ram_mhz(text), name, text)
        elif category == SSD:
            _set(specs, "storage_gb", find_storage(text), name, text)
            _set(specs, "ssd_interface", find_ssd_interface(text), name, text)
        elif category == MOTHERBOARD:
            _set(specs, "socket", find_socket(text), name, text)
            _set(specs, "chipset", find_chipset(text), name, text)


DEVICE_CATEGORIES = (PHONE, TABLET, CONSOLE, TV, AUDIO, CAMERA, WATCH, PRINTER, NETWORK, PERIPHERAL)


def _first_value(sources: list[tuple[str, str]], func):
    for name, text in sources:
        if not text:
            continue
        value = func(text)
        if value not in (None, "", "-"):
            return name, value, text
    return None


def _extract_device(specs: dict, sources: list[tuple[str, str]], category: str, title: str) -> None:
    """Телефоны, планшеты, консоли, ТВ, аудио, фото, часы, оргтехника, сеть, периферия."""
    brand = known_brand(title)
    _set(specs, "brand", brand, "title", title, 0.9)
    _set(specs, "model", find_device_model(title, brand), "title", title, 0.8)

    if category in (PHONE, TABLET, CONSOLE):
        found = _first_value(sources, find_device_storage)
        if found:
            _set(specs, "storage_gb", found[1], found[0], found[2])
    if category in (PHONE, TABLET):
        found = _first_value(sources, find_ram_gb)
        if found:
            _set(specs, "ram_gb", found[1], found[0], found[2])
        found = _first_value(sources, find_screen)
        if found:
            _set(specs, "screen_in", found[1], found[0], found[2])
    if category == TV:
        for key, func in (("screen_in", find_screen), ("resolution", find_resolution),
                          ("panel", find_panel), ("refresh_hz", find_refresh)):
            found = _first_value(sources, func)
            if found:
                _set(specs, key, found[1], found[0], found[2], 0.85)
    if category == AUDIO:
        found = _first_value(sources, find_audio_type)
        if found:
            _set(specs, "audio_type", found[1], found[0], found[2], 0.8)
    if category == CAMERA:
        found = _first_value(sources, find_camera_mount)
        if found:
            _set(specs, "mount", found[1], found[0], found[2], 0.8)
    if category == WATCH:
        found = _first_value(sources, find_watch_size)
        if found:
            _set(specs, "size_mm", found[1], found[0], found[2], 0.8)
    if category == PRINTER:
        found = _first_value(sources, find_printer_type)
        if found:
            _set(specs, "printer_type", found[1], found[0], found[2], 0.8)
    if category == NETWORK:
        found = _first_value(sources, find_wifi)
        if found:
            _set(specs, "wifi", found[1], found[0], found[2], 0.8)
    if category == PERIPHERAL:
        found = _first_value(sources, find_peripheral_type)
        if found:
            _set(specs, "peripheral_type", found[1], found[0], found[2], 0.8)


def _extract_desktop(specs: dict, sources: list[tuple[str, str]]) -> None:
    """Настольный ПК: те же поля, что у ноутбука, без экрана и батареи."""
    for name, text in sources:
        found = find_cpu(text)
        if found:
            specs["cpu"] = Spec("cpu", found[0], name, 0.95, text[:120])
            if found[1]:
                specs["cpu_gen"] = Spec("cpu_gen", str(found[1]), name, 0.9, text[:120])
            break
    for name, text in sources:
        gpu_model = find_gpu_model(text)
        if gpu_model:
            specs["gpu_model"] = Spec("gpu_model", gpu_model, name, 0.9, text[:120])
            specs["gpu"] = Spec("gpu", find_gpu(text) or gpu_model.upper(), name, 0.9, text[:120])
            break
    for name, text in sources:
        ram, disk, disk_type = parse_capacity(text)
        if ram:
            specs.setdefault("ram_gb", Spec("ram_gb", str(ram), name, 0.9, text[:120]))
        if disk:
            specs.setdefault("storage_gb", Spec("storage_gb", str(disk), name, 0.9, text[:120]))
        if disk_type:
            specs.setdefault("storage_type", Spec("storage_type", disk_type, name, 0.8, text[:120]))
        if ram and disk:
            break


def extract_specs(offer: Offer) -> Offer:
    """Заполняет offer.specs с провенансом. Отсутствующие ключи не создаются."""
    category = offer.category or detect_category(offer.title, offer.params, offer.description)
    offer.category = category

    sources = [
        ("params", clean_text(offer.params)),
        ("description", clean_text(offer.description)),
        ("title", clean_text(offer.title)),
    ]
    specs: dict[str, Spec] = {}

    if category in (None, LAPTOP, OTHER):
        brand, model = parse_brand_model(offer.title)
        if brand:
            specs["brand"] = Spec("brand", brand, "title", 0.9, offer.title[:80])
        if model:
            specs["model"] = Spec("model", model, "title", 0.8, offer.title[:80])
        _extract_laptop(specs, sources)
    elif category in DEVICE_CATEGORIES:
        _extract_device(specs, sources, category, offer.title)
    elif category == DESKTOP:
        brand = known_brand(offer.title)
        if brand:
            specs["brand"] = Spec("brand", brand, "title", 0.9, offer.title[:80])
        _extract_desktop(specs, sources)
    else:
        brand = known_brand(offer.title)
        if brand:
            specs["brand"] = Spec("brand", brand, "title", 0.9, offer.title[:80])
        _extract_component(specs, sources, category)

    offer.specs = specs
    offer.variant_key = variant_key_for(category, specs)
    return offer


def build_variant_key(specs: dict[str, Spec]) -> str:
    def part(key: str) -> str:
        item = specs.get(key)
        return item.value.lower() if item else "-"

    brand = part("brand")
    model = part("model")
    cpu = part("cpu")
    ram = part("ram_gb")
    disk = part("storage_gb")
    return f"{brand}|{model}|{cpu}|{ram}|{disk}"


def is_part_listing(offer: Offer, parts_regex: str) -> bool:
    """Запчасть или услуга, а не ноутбук.

    Описание намеренно не участвует: добросовестное указание дефекта
    («не работает подсветка») не делает товар запчастью. Решают заголовок
    и характеристики, которые продавец вынес в карточку.
    """
    try:
        pattern = re.compile(parts_regex, re.IGNORECASE)
    except re.error:
        return False
    blob = " ".join(filter(None, [offer.title, offer.params]))
    return bool(pattern.search(blob))


def missing_critical(offer: Offer) -> list[str]:
    labels = {
        "cpu": "процессор",
        "ram_gb": "объём ОЗУ",
        "storage_gb": "накопитель",
    }
    return [labels[k] for k in CRITICAL_KEYS if k not in offer.specs]
