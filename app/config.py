"""Настройки приложения из переменных окружения (в Docker они берутся из файла .env)."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Settings:
    db_host: str = "db"
    db_port: int = 5432
    db_name: str = "historian"
    db_user: str = "historian"
    db_password: str = "historian"
    # Учётная запись Grafana в базе: только чтение данных тегов
    reader_user: str = "grafana_reader"
    reader_password: str = "grafana_reader"
    # Адрес Grafana для ссылок в интерфейсе. Если пусто, берутся этот компьютер и порт ниже
    grafana_url: str = ""
    graphite_token: str = ""
    grafana_port: int = 3000
    grafana_host: str = "127.0.0.1"
    # Папка дашбордов, сохранённых со страницы «Графики»: за ней следит Grafana
    dashboards_dir: str = "data/dashboards"
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"
    pause_copy: bool = False
    spawn_worker: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            db_host=_env("DB_HOST", cls.db_host),
            db_port=int(_env("DB_PORT", str(cls.db_port))),
            db_name=_env("DB_NAME", cls.db_name),
            db_user=_env("DB_USER", cls.db_user),
            db_password=os.environ.get("DB_PASSWORD", cls.db_password),
            reader_user=_env("GRAFANA_DB_USER", cls.reader_user),
            reader_password=os.environ.get("GRAFANA_DB_PASSWORD", cls.reader_password),
            graphite_token=_env("H2G_GRAPHITE_TOKEN"),
            grafana_url=_env("GRAFANA_URL").rstrip("/"),
            grafana_port=int(_env("GRAFANA_PORT", str(cls.grafana_port))),
            grafana_host=_env("H2G_GRAFANA_HOST", cls.grafana_host),
            dashboards_dir=_env("SAVED_DASHBOARDS_DIR", cls.dashboards_dir),
            host=_env("WEB_HOST", cls.host),
            port=int(_env("WEB_PORT", str(cls.port))),
            log_level=_env("LOG_LEVEL", cls.log_level).upper(),
            pause_copy=_env("H2G_PAUSE_COPY") == "1",
            spawn_worker=_env("H2G_CALCULATIONS", "1") == "1",
        )
