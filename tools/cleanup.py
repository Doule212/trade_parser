"""Уборка за парсером: кеши браузерного профиля и забытые картинки.

Фото товаров на диск не скачиваются вообще — в базе лежат только ссылки,
картинку забирает сервер модели. Поэтому чистить после анализа нечего; этот
скрипт убирает то, что действительно растёт: кеш Chrome и остатки разведки.

Сессия не трогается: Cookies, Local Storage и Login Data остаются на месте,
иначе профиль потеряет вход и площадка снова попросит проверку.
"""

import argparse
import pathlib
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROFILE = ROOT / "data" / "profile-avito"

# Кеши и метрики: Chrome создаёт их заново сам.
CACHE_DIRS = (
    "BrowserMetrics",
    "optimization_guide_model_store",
    "GrShaderCache",
    "ShaderCache",
    "Crashpad",
    "Default/Cache",
    "Default/Code Cache",
    "Default/GPUCache",
    "Default/DawnGraphiteCache",
    "Default/DawnWebGPUCache",
    "Default/Service Worker/CacheStorage",
)

# Ни при каких условиях: это вход на площадку.
KEEP = ("Cookies", "Login Data", "Local Storage", "Network", "Preferences", "History")

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def folder_size(path: pathlib.Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def clean_caches(dry_run: bool) -> list[str]:
    """Удаляет кеши. Возвращает то, что удалить не удалось целиком."""
    leftover: list[str] = []
    for relative in CACHE_DIRS:
        target = PROFILE / relative
        if not target.exists():
            continue
        if dry_run:
            continue
        shutil.rmtree(target, ignore_errors=True)
        # Пустая папка — это не остаток: важно, остались ли в ней файлы.
        if target.exists() and any(item.is_file() for item in target.rglob("*")):
            leftover.append(relative)
    return leftover


def clean_probe_images(dry_run: bool) -> tuple[int, list[pathlib.Path]]:
    folder = ROOT / "inbox" / "captcha"
    removed: list[pathlib.Path] = []
    freed = 0
    if not folder.is_dir():
        return 0, removed
    for item in sorted(folder.iterdir()):
        if not item.is_file() or item.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        freed += item.stat().st_size
        removed.append(item)
        if not dry_run:
            item.unlink(missing_ok=True)
    return freed, removed


def main() -> int:
    parser = argparse.ArgumentParser(description="Уборка кешей профиля и остатков")
    parser.add_argument("--dry-run", action="store_true", help="только показать")
    args = parser.parse_args()

    if not PROFILE.exists():
        print(f"профиля нет: {PROFILE}")
        return 0

    before = folder_size(PROFILE)
    leftover = clean_caches(args.dry_run)
    freed_images, images = clean_probe_images(args.dry_run)
    after = folder_size(PROFILE)
    freed = max(0, before - after)

    action = "можно освободить" if args.dry_run else "освобождено"
    print(f"профиль: {before / 1024 / 1024:.1f} МБ → {after / 1024 / 1024:.1f} МБ")
    print(f"{action} кешами: {freed / 1024 / 1024:.1f} МБ")
    print(f"{action} картинками: {freed_images / 1024:.0f} КБ ({len(images)} файлов)")
    if leftover:
        print(f"осталось из-за запущенного Chrome: {', '.join(leftover)}")
        print("закрой браузер профиля и повтори — освободит остальное")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
