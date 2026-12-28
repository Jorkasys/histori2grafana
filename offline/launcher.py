"""historian2grafana без Docker: PostgreSQL, Grafana и приложение из этой папки.

Комплект собирает offline/build-offline.ps1 на компьютере с интернетом. На
компьютере без интернета всё запускается файлами:

    start.bat   →  python launcher.py start   — база, Grafana и приложение
    stop.bat    →  python launcher.py stop    — остановить базу и Grafana
    check.bat   →  python launcher.py check [СЕРВЕР [ПОРТ]] — проверка связи

Порты и пароли лежат в файле .env рядом (он создаётся из .env.example при
первом запуске), данные в папке data.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / "runtime"
DATA = ROOT / "data"
PG_BIN = RUNTIME / "pgsql" / "bin"
PG_DATA = DATA / "postgres"
PG_LOG = DATA / "postgres.log"
GRAFANA_HOME = RUNTIME / "grafana"
GRAFANA_DATA = DATA / "grafana"
GRAFANA_LOG = DATA / "grafana.log"
GRAFANA_PID = DATA / "grafana.pid"
SAVED_DASHBOARDS = DATA / "dashboards"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

DB_NAME = "historian"
DB_USER = "historian"
READER = "grafana_reader"
DEFAULTS = {
    "APP_PORT": "8000", "GRAFANA_PORT": "3000", "DB_PORT": "55432",
    "DB_PASSWORD": "historian", "GRAFANA_DB_PASSWORD": "grafana_reader",
    "GRAFANA_ADMIN_USER": "admin", "GRAFANA_ADMIN_PASSWORD": "admin",
    "GRAFANA_URL": "", "HISTORIAN_OLD_TLS": "0", "LOG_LEVEL": "INFO",
    "H2G_MODE": "local", "GRAFANA_BIND_ADDRESS": "", "H2G_CALCULATIONS": "1",
}


class Stop(Exception):
    """Понятная ошибка запуска: печатаем и выходим."""


# ---------------------------------------------------------------------------
#  Настройки
# ---------------------------------------------------------------------------
def settings() -> dict[str, str]:
    env_file = ROOT / ".env"
    if not env_file.exists() and (ROOT / ".env.example").exists():
        template = (ROOT / ".env.example").read_text(encoding="utf-8-sig")
        if not (PG_DATA / "PG_VERSION").exists():
            for name in ("DB_PASSWORD", "GRAFANA_DB_PASSWORD", "GRAFANA_ADMIN_PASSWORD"):
                template = re.sub(rf"^{name}=.*$", name+"="+secrets.token_urlsafe(32), template, flags=re.M)
        env_file.write_text(template,encoding="utf-8")
    values = dict(DEFAULTS)
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    for key in ("APP_PORT", "GRAFANA_PORT", "DB_PORT"):
        if not values[key].isdigit() or not 1 <= int(values[key]) <= 65535:
            raise Stop(f"в файле .env {key} должен быть числом, а там {values[key]!r}")
    if values["H2G_MODE"] not in ("local", "viewer"):
        raise Stop("В .env укажите H2G_MODE=local или H2G_MODE=viewer.")
    if values["H2G_MODE"] == "viewer":
        if values["GRAFANA_ADMIN_PASSWORD"] == DEFAULTS["GRAFANA_ADMIN_PASSWORD"]:
            raise Stop("Для сетевого доступа задайте собственный пароль Grafana и проверьте его входом.")
        try:
            address = ipaddress.IPv4Address(values["GRAFANA_BIND_ADDRESS"])
            if address.is_loopback or address.is_unspecified or address.is_multicast:
                raise ValueError
        except ValueError as exc:
            raise Stop("Для режима viewer укажите IPv4-адрес интерфейса ВМ в GRAFANA_BIND_ADDRESS.") from exc
    values["H2G_GRAPHITE_TOKEN"] = secrets.token_urlsafe(32)
    return values


def grafana_address(cfg: dict[str, str]) -> str:
    return cfg["GRAFANA_BIND_ADDRESS"] if cfg["H2G_MODE"] == "viewer" else "127.0.0.1"


def app_environment(cfg: dict[str, str]) -> None:
    """Задать переменные окружения для приложения. Вызывать до его импорта."""
    os.environ.update({
        "DB_HOST": "127.0.0.1", "DB_PORT": cfg["DB_PORT"], "DB_NAME": DB_NAME,
        "DB_USER": DB_USER, "DB_PASSWORD": cfg["DB_PASSWORD"],
        "GRAFANA_DB_USER": READER, "GRAFANA_DB_PASSWORD": cfg["GRAFANA_DB_PASSWORD"],
        "GRAFANA_PORT": cfg["GRAFANA_PORT"],
        "GRAFANA_URL": cfg["GRAFANA_URL"] or f"http://{grafana_address(cfg)}:{cfg['GRAFANA_PORT']}",
        "H2G_GRAFANA_HOST": grafana_address(cfg),
        "H2G_GRAPHITE_TOKEN": cfg["H2G_GRAPHITE_TOKEN"],
        "H2G_LOG_DIR": str(DATA / "log"),
        "H2G_CALCULATIONS": cfg["H2G_CALCULATIONS"],
        "SAVED_DASHBOARDS_DIR": str(SAVED_DASHBOARDS),
        "WEB_HOST": "127.0.0.1", "WEB_PORT": cfg["APP_PORT"],
        "HISTORIAN_OLD_TLS": cfg["HISTORIAN_OLD_TLS"], "LOG_LEVEL": cfg["LOG_LEVEL"],
        "FREETDSCONF": str(ROOT / "docker" / "freetds.conf"),
    })


def version() -> str:
    """Версия приложения из файла, без импорта: пакет app при импорте читает
    переменные окружения, а они к этому моменту ещё не заданы."""
    text = (ROOT / "app" / "__init__.py").read_text(encoding="utf-8")
    found = re.search(r'__version__ = "([^"]+)"', text)
    return found.group(1) if found else "?"


def port_busy(port: int, address: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((address, port)) == 0


def tail(path: Path, lines: int = 15) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(text[-lines:])


# ---------------------------------------------------------------------------
#  PostgreSQL
# ---------------------------------------------------------------------------
def pg_running() -> bool:
    if not (PG_DATA / "PG_VERSION").exists():
        return False
    result = subprocess.run([str(PG_BIN / "pg_ctl.exe"), "-D", str(PG_DATA), "status"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=NO_WINDOW)
    return result.returncode == 0


def init_postgres(cfg: dict[str, str]) -> None:
    print("  Первый запуск: создаю базу данных в папке data\\postgres…")
    DATA.mkdir(exist_ok=True)
    pwfile = DATA / "initdb.pw"
    pwfile.write_text(cfg["DB_PASSWORD"], encoding="utf-8")
    try:
        # initdb не оставляет фоновых процессов, так что его вывод можно читать целиком
        result = subprocess.run(
            [str(PG_BIN / "initdb.exe"), "-D", str(PG_DATA), "-U", DB_USER,
             f"--pwfile={pwfile}", "-E", "UTF8", "--no-locale", "-A", "scram-sha-256"],
            capture_output=True, encoding="oem", errors="replace", creationflags=NO_WINDOW)
    finally:
        pwfile.unlink(missing_ok=True)
    if result.returncode:
        shutil.rmtree(PG_DATA, ignore_errors=True)
        raise Stop("не удалось создать базу данных:\n" + (result.stderr or result.stdout))
    with open(PG_DATA / "postgresql.conf", "a", encoding="utf-8") as conf:
        conf.write("\n# historian2grafana: база видна только с этого компьютера\n"
                   "listen_addresses = '127.0.0.1'\n")


def start_postgres(cfg: dict[str, str]) -> bool:
    """Запустить PostgreSQL. Вернёт False, если она уже работала."""
    if not (PG_DATA / "PG_VERSION").exists():
        init_postgres(cfg)
    if pg_running():
        print("  PostgreSQL уже работает")
        return False
    port = int(cfg["DB_PORT"])
    if port_busy(port):
        raise Stop(f"порт {port} занят другой программой — поменяйте DB_PORT в файле .env")
    print(f"  Запускаю PostgreSQL (порт {port})…")
    # Вывод pg_ctl не перехватываем: сервер унаследовал бы наш канал, и мы
    # ждали бы его остановки. Всё, что нужно, сервер пишет в postgres.log
    result = subprocess.run(
        [str(PG_BIN / "pg_ctl.exe"), "-D", str(PG_DATA), "-l", str(PG_LOG),
         "-o", f"-p {port}", "-w", "-t", "90", "start"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW)
    if result.returncode:
        raise Stop("PostgreSQL не запустилась. Последние строки data\\postgres.log:\n"
                   + tail(PG_LOG))
    return True


def stop_postgres() -> None:
    if not pg_running():
        return
    print("  Останавливаю PostgreSQL…")
    subprocess.run([str(PG_BIN / "pg_ctl.exe"), "-D", str(PG_DATA), "-m", "fast", "-w",
                    "stop"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)


def create_database(cfg: dict[str, str]) -> None:
    import asyncpg

    async def run() -> None:
        last = None
        for _ in range(30):
            try:
                conn = await asyncpg.connect(host="127.0.0.1", port=int(cfg["DB_PORT"]),
                                             user=DB_USER, password=cfg["DB_PASSWORD"],
                                             database="postgres", timeout=5)
                break
            except (OSError, asyncpg.PostgresError, asyncio.TimeoutError) as exc:
                last = exc
                await asyncio.sleep(1)
        else:
            raise Stop(f"не удалось подключиться к базе: {last}. Если вы меняли DB_PASSWORD "
                       "после первого запуска — верните прежний пароль в .env")
        try:
            if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", DB_NAME):
                await conn.execute(f'CREATE DATABASE "{DB_NAME}"')
        finally:
            await conn.close()

    asyncio.run(run())


# ---------------------------------------------------------------------------
#  Grafana
# ---------------------------------------------------------------------------
def start_grafana(cfg: dict[str, str]) -> subprocess.Popen | None:
    port = int(cfg["GRAFANA_PORT"])
    if port_busy(port, grafana_address(cfg)):
        print(f"  Grafana уже работает (порт {port} занят)")
        return None
    print(f"  Запускаю Grafana (порт {port})…")
    GRAFANA_DATA.mkdir(parents=True, exist_ok=True)
    SAVED_DASHBOARDS.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "GF_PATHS_DATA": str(GRAFANA_DATA),
        "GF_PATHS_LOGS": str(GRAFANA_DATA / "log"),
        "GF_PATHS_PLUGINS": str(GRAFANA_DATA / "plugins"),
        "GF_PATHS_PROVISIONING": str(ROOT / "grafana" / "provisioning"),
        "GF_SERVER_HTTP_PORT": str(port),
        "GF_SERVER_HTTP_ADDR": grafana_address(cfg),
        "GF_SECURITY_ADMIN_USER": cfg["GRAFANA_ADMIN_USER"],
        "GF_SECURITY_ADMIN_PASSWORD": cfg["GRAFANA_ADMIN_PASSWORD"],
        "GF_AUTH_ANONYMOUS_ENABLED": "false",
        "GF_AUTH_ANONYMOUS_ORG_ROLE": "Viewer",
        "GF_USERS_ALLOW_SIGN_UP": "false",
        "GF_USERS_VIEWERS_CAN_EDIT": "false",
        "GF_USERS_AUTO_ASSIGN_ORG_ROLE": "Viewer",
        "H2G_GRAPHITE_TOKEN": cfg["H2G_GRAPHITE_TOKEN"],
        "GF_ANALYTICS_REPORTING_ENABLED": "false",
        "GF_ANALYTICS_CHECK_FOR_UPDATES": "false",
        "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES": "false",
        # Без интернета: не скачивать плагины и новости при запуске
        "GF_PLUGINS_PREINSTALL_DISABLED": "true",
        "GF_NEWS_NEWS_FEED_ENABLED": "false",
        "GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH":
            str(ROOT / "grafana" / "dashboards" / "historian.json"),
        # Для файлов в grafana/provisioning
        "DB_ADDRESS": f"127.0.0.1:{cfg['DB_PORT']}",
        "DB_NAME": DB_NAME,
        "GRAFANA_DB_USER": READER,
        "GRAFANA_DB_PASSWORD": cfg["GRAFANA_DB_PASSWORD"],
        "DASHBOARDS_DIR": str(ROOT / "grafana" / "dashboards"),
        "SAVED_DASHBOARDS_DIR": str(SAVED_DASHBOARDS),
        "APP_URL": f"http://127.0.0.1:{cfg['APP_PORT']}",
    })
    log = open(GRAFANA_LOG, "ab")
    # Без своего окна: Grafana работает в фоне и не мешает окну приложения
    proc = subprocess.Popen([str(GRAFANA_HOME / "bin" / "grafana.exe"), "server",
                             "--homepath", str(GRAFANA_HOME)],
                            cwd=str(GRAFANA_HOME), env=env, stdin=subprocess.DEVNULL,
                            stdout=log, stderr=subprocess.STDOUT,
                            creationflags=NO_WINDOW | NEW_GROUP)
    GRAFANA_PID.write_text(str(proc.pid), encoding="ascii")
    return proc


def stop_grafana() -> None:
    try:
        pid = int(GRAFANA_PID.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return
    print("  Останавливаю Grafana…")
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    GRAFANA_PID.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
#  Команды
# ---------------------------------------------------------------------------
def open_browser_when_ready(port: int) -> None:
    url = f"http://localhost:{port}"
    for _ in range(120):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2):
                break
        except OSError:
            time.sleep(0.5)
    else:
        return
    print(f"\n  Приложение: {url}")
    webbrowser.open(url)


def start(open_browser: bool = True) -> None:
    cfg = settings()
    app_port = int(cfg["APP_PORT"])
    print(f"historian2grafana {version()} — запуск\n")
    if port_busy(app_port):
        raise Stop(f"порт {app_port} уже занят: приложение, вероятно, уже запущено в другом "
                   "окне. Откройте http://localhost:" + str(app_port) + " или поменяйте "
                   "APP_PORT в .env")
    started_pg = False
    grafana = None
    try:
        started_pg = start_postgres(cfg)
        create_database(cfg)
        grafana = start_grafana(cfg)
        print("  Учётная запись приложения создаётся через admin.bat. Начальный пароль Grafana указан в .env.")
        print(f"\n  Приложение:  http://127.0.0.1:{app_port}")
        print(f"  Grafana:     http://{grafana_address(cfg)}:{cfg['GRAFANA_PORT']}")
        print("\n  Не закрывайте это окно, пока работаете. Остановить: Ctrl+C.\n")
        app_environment(cfg)
        if open_browser:
            threading.Thread(target=open_browser_when_ready, args=(app_port,), daemon=True).start()
        from app.__main__ import main as run_app
        run_app()
    except KeyboardInterrupt:
        pass
    finally:
        print("\nОстанавливаю…")
        try:
            if grafana is not None:
                grafana.terminate()
                grafana.wait(timeout=15)
                GRAFANA_PID.unlink(missing_ok=True)
        finally:
            if started_pg:
                stop_postgres()


def stop() -> None:
    print("historian2grafana — остановка\n")
    stop_grafana()
    stop_postgres()
    print("\n  Готово. Окно приложения (если открыто) закройте вручную.")


def check(args: list[str]) -> int:
    cfg = settings()
    app_environment(cfg)
    if not args:
        # Проверка сохранённых настроек читает их из базы
        start_postgres(cfg)
    from app.check import main as run_check

    sys.argv = ["check", *args]
    return run_check()


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else "start"
    try:
        if command == "start":
            from maintenance import install_lock
            with install_lock(ROOT):
                start(open_browser="--no-browser" not in sys.argv)
        elif command == "admin":
            from maintenance import install_lock
            with install_lock(ROOT):
                cfg = settings()
                app_environment(cfg)
                started = start_postgres(cfg)
                try:
                    create_database(cfg)
                    from app.admin import main as configure
                    return configure("--reset" in sys.argv[2:])
                finally:
                    if started:
                        stop_postgres()
        elif command == "stop":
            stop()
        elif command == "check":
            return check(sys.argv[2:])
        elif command in ("backup", "restore", "update", "diagnostics"):
            from maintenance import main as maintenance
            return maintenance([command, *sys.argv[2:], "--root", str(ROOT)])
        else:
            print(__doc__)
            return 2
    except (Stop, RuntimeError) as exc:
        print(f"\nОШИБКА: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
