"""Загрузка конфигурации.

Настройки живут в config.yaml рядом с кодом; в коде нет ни адресов площадок,
ни числовых лимитов, ни селекторов (ТЗ §31).
"""

import json
import pathlib


class ConfigError(RuntimeError):
    pass


class Config:
    def __init__(self, data: dict, base_dir: pathlib.Path):
        self.data = data or {}
        self.base_dir = base_dir

    def get(self, *keys, default=None):
        cur = self.data
        for key in keys:
            if not isinstance(cur, dict) or key not in cur:
                return default
            cur = cur[key]
        return cur

    @property
    def profiles(self) -> list[dict]:
        return [p for p in (self.data.get("profiles") or []) if p.get("enabled", True)]

    def profile(self, name: str) -> dict:
        for item in self.data.get("profiles") or []:
            if item.get("name") == name:
                return item
        raise ConfigError(f"профиль не найден: {name}")

    def source(self, name: str) -> dict:
        return self.get("sources", name) or {}

    def db_path(self) -> pathlib.Path:
        raw = self.data.get("database") or "data/parser.sqlite3"
        path = pathlib.Path(raw)
        return path if path.is_absolute() else self.base_dir / path


def load_config(path: str | pathlib.Path) -> Config:
    p = pathlib.Path(path)
    if not p.exists():
        raise ConfigError(f"конфигурация не найдена: {p}")
    text = p.read_text(encoding="utf-8")
    data: dict
    if p.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError as exc:  # pragma: no cover - зависит от окружения
            raise ConfigError("нужен PyYAML: pip install pyyaml") from exc
        data = yaml.safe_load(text) or {}
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ConfigError("корень конфигурации должен быть словарём")
    return Config(data, base_dir=p.parent)
