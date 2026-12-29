"""Автономное обслуживание Windows-комплекта."""

import argparse
from contextlib import contextmanager, nullcontext
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

PROGRAM_DIRS = {"app", "web", "grafana", "docker", "docs"}
PROGRAM_FILES = {
    "launcher.py", "maintenance.py", "start.bat", "stop.bat", "check.bat",
    "update.bat", "backup.bat", "restore.bat", "diagnostics.bat", "admin.bat",
    "README.md", "CHANGES.md", "LICENSE", ".env.example",
}
PAYLOAD = "historian2grafana-offline"
CONFIG_TABLES = ("app_setting", "script", "script_script_id_seq", "tag", "tag_tag_id_seq",
                 "tag_profile", "calendar", "calendar_calendar_id_seq", "calendar_version",
                 "script_revision", "calculation", "calculation_calculation_id_seq",
                 "calculation_version", "calculation_dependency", "calculation_tag",
                 "asset", "asset_asset_id_seq", "asset_tag", "material", "material_material_id_seq",
                 "material_property", "balance_version", "balance_component",
                 "event_rule", "event_input", "diagram", "diagram_diagram_id_seq", "diagram_version",
                 "user_account", "user_account_user_id_seq", "audit_log", "audit_log_id_seq",
                 "diagram_draft", "diagram_draft_draft_id_seq",
                 "asset_link", "asset_link_link_id_seq", "asset_link_version")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
reserved_path = getattr(os.path, "isreserved", lambda name: PureWindowsPath(name).is_reserved())


def fail(message):
    raise RuntimeError(message)


@contextmanager
def install_lock(root):
    import msvcrt

    with (root / ".maintenance.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("Закройте приложение или дождитесь окончания обслуживания.") from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def load_launcher(root):
    spec = importlib.util.spec_from_file_location("installed_launcher", root / "launcher.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stopped(root, launcher, cfg):
    address = cfg.get("GRAFANA_BIND_ADDRESS") if cfg.get("H2G_MODE") == "viewer" else "127.0.0.1"
    ports = [("127.0.0.1", cfg[k]) for k in ("APP_PORT", "DB_PORT")]
    ports.append((address, cfg["GRAFANA_PORT"]))
    for host, port in ports:
        try:
            sock = socket.create_connection((host, int(port)), timeout=0.5)
        except OSError:
            continue
        sock.close()
        fail(f"Порт {port} занят. Закройте окно start.bat и дождитесь остановки.")
    if launcher.pg_running() or (root / "data/postgres/postmaster.pid").exists():
        fail("Кластер PostgreSQL запущен или остался файл postmaster.pid. Проверьте состояние базы.")


def job_dir(root, prefix):
    base = root / "backups"
    base.mkdir(exist_ok=True)
    path = base / f"{prefix}-{datetime.now():%Y%m%d-%H%M%S-%f}"
    path.mkdir()
    return path


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def ordinary(path):
    if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
        fail(f"Обслуживание ссылки или точки подключения требует отдельной процедуры: {path}")


def copy_tree(path, target):
    ordinary(path)
    for child in path.rglob("*"):
        ordinary(child)
    shutil.copytree(path, target)


def tree_size(path):
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def compatibility(root):
    pg = root / "runtime/pgsql"
    artifacts = [pg / "bin/postgres.exe", *sorted((pg / "lib").glob("timescaledb*.dll"))]
    return {p.name: digest(p) for p in artifacts if p.is_file()}


def copy_env(root, target):
    path = root / ".env"
    if path.is_file():
        ordinary(path)
        shutil.copy2(path, target / ".env")


def pg_command(root, cfg, executable, *args):
    env = {**os.environ, "PGPASSWORD": cfg["DB_PASSWORD"]}
    return subprocess.run(
        [str(root / "runtime/pgsql/bin" / f"{executable}.exe"),
         "-h", "127.0.0.1", "-p", cfg["DB_PORT"], "-U", "historian", "-d", "historian", *args],
        cwd=root, env=env, check=True, creationflags=NO_WINDOW, capture_output=True,
    )


def check_cold_cluster(folder):
    cluster = folder / "data/postgres"
    if not all(path.is_file() and path.stat().st_size for path in
               (cluster / "PG_VERSION", cluster / "global/pg_control")) or not (cluster / "base").is_dir():
        fail("В полной копии отсутствуют обязательные файлы кластера PostgreSQL.")
    if (cluster / "postmaster.pid").exists():
        fail("В полной копии найден postmaster.pid. Нужна копия остановленного PostgreSQL.")


def cold_inventory(folder):
    files = [p for p in (folder / "data").rglob("*") if p.is_file()]
    if (folder / ".env").is_file():
        files.append(folder / ".env")
    return {path.relative_to(folder).as_posix(): digest(path) for path in files}


def backup(root, launcher, cfg, mode, *, before_update=False):
    stopped(root, launcher, cfg)
    data = root / "data"
    target = job_dir(root, mode)
    copy_env(root, target)
    manifest = {"format": 1, "mode": mode, "postgres_files": compatibility(root)}
    if mode == "full":
        cluster_exists = (data / "postgres").exists()
        if cluster_exists or not before_update:
            check_cold_cluster(root)
        if shutil.disk_usage(root).free < tree_size(data):
            fail("Недостаточно места для холодной копии данных.")
        if data.is_dir():
            copy_tree(data, target / "data")
        manifest.update(format=2, files=cold_inventory(target), rollback_only=not cluster_exists)
    else:
        if not (data / "postgres/PG_VERSION").exists():
            fail("Сначала запустите комплект и создайте базу данных.")
        started = launcher.start_postgres(cfg)
        try:
            selection = [arg for table in CONFIG_TABLES for arg in ("--table", f"public.{table}")]
            pg_command(root, cfg, "pg_dump", "--data-only", "--no-owner", "--no-privileges",
                       "--format=custom", "--file", str(target / "configuration.dump"), *selection)
        finally:
            if started:
                launcher.stop_postgres()
        for name in ("grafana", "dashboards", "configuration"):
            if (data / name).is_dir():
                copy_tree(data / name, target / name)
    (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return target


def move_aside(path, folder):
    if path.exists():
        ordinary(path)
        path.replace(folder / path.name)


def swap_state(root, saved, staging, manifest):
    """Замена данных с сохранением прежних данных в соседней папке."""
    for name in ("data", ".env"):
        source = saved / name
        if source.is_dir():
            copy_tree(source, staging / name)
        elif source.is_file():
            ordinary(source)
            shutil.copy2(source, staging / name)
    check_cold_cluster(staging)
    if manifest["format"] == 2 and cold_inventory(staging) != manifest.get("files"):
        fail("Состав или контрольные суммы файлов полной копии не совпадают с манифестом.")
    previous = job_dir(root, "before-restore")
    moved = []
    try:
        for name in ("data", ".env"):
            move_aside(root / name, previous)
            moved.append(name)
            if (staging / name).exists():
                (staging / name).replace(root / name)
    except BaseException:
        for name in reversed(moved):
            move_aside(root / name, staging)
            if (previous / name).exists():
                (previous / name).replace(root / name)
        raise
    return previous


def restore(root, launcher, cfg, saved):
    stopped(root, launcher, cfg)
    manifest_file = saved / "manifest.json"
    if not manifest_file.is_file():
        fail("Не найден манифест готовой резервной копии. Копия могла быть использована при откате.")
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    if manifest["format"] not in (1, 2):
        fail("Неизвестный формат резервной копии.")
    if manifest["mode"] == "full":
        if manifest.get("rollback_only"):
            fail("Эта копия создана до первого запуска и не содержит кластера PostgreSQL.")
        check_cold_cluster(saved)
        if compatibility(root) != manifest["postgres_files"]:
            fail("Для холодного восстановления нужны сохранённые версии PostgreSQL и TimescaleDB.")
        stage = job_dir(root, "restore-stage")
        previous = swap_state(root, saved, stage, manifest)
        print(f"Предыдущее состояние сохранено в {previous}")
    elif manifest["mode"] == "config":
        restore_config(root, launcher, cfg, saved)
    else:
        fail("Неизвестный режим резервного копирования.")


def restore_config(root, launcher, cfg, saved):
    local = root / "data"
    staged = job_dir(root, "config-stage")
    for name in ("grafana", "dashboards", "configuration"):
        if (saved / name).is_dir():
            copy_tree(saved / name, staged / name)
    copy_env(saved, staged)
    # Пароль к действующему кластеру берётся из настройки целевого комплекта.
    # Файл .env из исходного комплекта сохраняется рядом для выборочного переноса.
    started = launcher.start_postgres(cfg)
    try:
        empty = pg_command(root, cfg, "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-c",
            "SELECT NOT (EXISTS (SELECT FROM app_setting) OR EXISTS (SELECT FROM tag) "
            "OR EXISTS (SELECT FROM script) OR EXISTS (SELECT FROM calendar) "
            "OR EXISTS (SELECT FROM calculation) OR EXISTS (SELECT FROM asset) "
            "OR EXISTS (SELECT FROM material) "
            "OR EXISTS (SELECT FROM tag_value))")
        if empty.stdout.strip() != b"t":
            fail("Для восстановления конфигурации нужна чистая база после первого запуска комплекта.")
        pg_command(root, cfg, "pg_restore", "--data-only", "--exit-on-error", "--single-transaction",
                   "--no-owner", "--no-privileges", str(saved / "configuration.dump"))
    finally:
        if started:
            launcher.stop_postgres()
    previous = job_dir(root, "before-config")
    for name in ("grafana", "dashboards", "configuration"):
        if (staged / name).exists():
            move_aside(local / name, previous)
            (staged / name).replace(local / name)
    print(f"Предыдущие файлы Grafana: {previous}. Исходный .env для сверки: {staged}")


def extract_update(archive, expected, target):
    if not re.fullmatch(r"[a-fA-F0-9]{64}", expected) or digest(archive) != expected.lower():
        fail("Контрольная сумма SHA-256 архива не совпадает.")
    with zipfile.ZipFile(archive) as package:
        entries = []
        seen = set()
        for item in package.infolist():
            parts = PurePosixPath(item.filename).parts
            if not parts or parts[0] != PAYLOAD:
                continue
            path = parts[1:]
            if not path:
                continue
            invalid = (any(part in (".", "..") or re.search(r'[\\:*?"<>|\x00-\x1f]', part) or
                           part.endswith((" ", ".")) or reserved_path(part)
                           for part in path)
                       or stat.S_ISLNK(item.external_attr >> 16)
                       or (path[0] not in PROGRAM_DIRS and (len(path) != 1 or path[0] not in PROGRAM_FILES)))
            if invalid:
                fail(f"Недопустимый путь в архиве: {item.filename}")
            key = tuple(part.casefold() for part in path)
            if key in seen:
                fail(f"Повторяющийся путь в архиве: {item.filename}")
            seen.add(key)
            entries.append((item, target.joinpath(*path)))
        if shutil.disk_usage(target).free < sum(i.file_size for i, _ in entries):
            fail("Недостаточно места для распаковки обновления.")
        for item, path in entries:
            if item.is_dir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with package.open(item) as source, path.open("xb") as dest:
                    shutil.copyfileobj(source, dest)
    for path in ("app/__init__.py", "web/index.html", "launcher.py"):
        if not (target / path).is_file():
            fail("В архиве отсутствуют обязательные файлы программы.")


def version_tuple(path):
    found = re.search(r'__version__ = "(\d+\.\d+\.\d+)"',
                      (path / "app/__init__.py").read_text(encoding="utf-8"))
    if not found:
        fail("Не удалось определить версию комплекта.")
    return tuple(map(int, found[1].split(".")))


def read_health(url):
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=1) as response:
        return json.load(response)


def diagnostics(cfg):
    import getpass
    import http.cookiejar
    root = f"http://127.0.0.1:{cfg['APP_PORT']}/api"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    headers = {"Content-Type": "application/json", "X-H2G-Request":"1"}

    def fetch(path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        with opener.open(urllib.request.Request(root+path, data, headers), timeout=15) as result:
            return json.load(result)

    fetch("/auth/login", {"login":input("Логин администратора: "), "password":getpass.getpass("Пароль: ")})
    headers["X-H2G-CSRF"] = fetch("/auth/me")["user"]["csrf"]
    try:
        return fetch("/v2/system")
    finally:
        fetch("/auth/logout", {})


def smoke(root):
    launcher = load_launcher(root)
    cfg = launcher.settings()
    stopped(root, launcher, cfg)
    started_db, grafana, app = False, None, None
    try:
        started_db = launcher.start_postgres(cfg)
        launcher.create_database(cfg)
        grafana = launcher.start_grafana(cfg)
        launcher.app_environment(cfg)
        env = {**os.environ, "H2G_PAUSE_COPY": "1", "PYTHONIOENCODING": "utf-8"}
        log_path = root / "data/update-check.log"
        with log_path.open("ab") as log:
            app = subprocess.Popen([sys.executable, "-m", "app"], cwd=root, env=env,
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=NO_WINDOW)
        deadline = time.monotonic() + 120
        expected = ".".join(map(str, version_tuple(root)))
        while time.monotonic() < deadline and app.poll() is None and (
                grafana is not None and grafana.poll() is None):
            try:
                info = read_health(f"http://127.0.0.1:{cfg['APP_PORT']}/api/info")
                health = read_health(f"http://{launcher.grafana_address(cfg)}:{cfg['GRAFANA_PORT']}/api/health")
                if info["version"] == expected and health.get("database") == "ok":
                    return
            except (OSError, ValueError):
                pass
            time.sleep(0.5)
        fail(f"Проверка запуска не прошла. Журнал: {log_path}")
    finally:
        try:
            for proc in (app, grafana):
                if proc is not None:
                    proc.terminate()
                    proc.wait(timeout=15)
            if grafana is not None:
                launcher.GRAFANA_PID.unlink(missing_ok=True)
        finally:
            if started_db:
                launcher.stop_postgres()


def update(root, launcher, cfg, archive, expected):
    stopped(root, launcher, cfg)
    staged = job_dir(root, "update-stage")
    extract_update(archive, expected, staged)
    if version_tuple(root) > version_tuple(staged):
        fail("Для возврата на предыдущую версию используйте резервную копию.")
    saved = backup(root, launcher, cfg, "full", before_update=True)
    old = job_dir(root, "program-before-update")
    exchanged = []
    smoke_started = False
    try:
        for path in sorted(staged.iterdir()):
            move_aside(root / path.name, old)
            exchanged.append(path.name)
            path.replace(root / path.name)
        smoke_started = True
        smoke(root)
    except (Exception, KeyboardInterrupt):
        stopped(root, launcher, cfg)
        if smoke_started:
            # Копия уже находится на том же диске. Сохраняем неудавшееся состояние
            # для диагностики и возвращаем данные без второй копии всего кластера.
            failed = job_dir(root, "failed-update")
            (saved / "manifest.json").replace(saved / "rollback-used.json")
            for name in ("data", ".env"):
                move_aside(root / name, failed)
                if (saved / name).exists():
                    (saved / name).replace(root / name)
        for name in reversed(exchanged):
            move_aside(root / name, staged)
            if (old / name).exists():
                (old / name).replace(root / name)
        print("Предыдущий комплект восстановлен.")
        raise
    print(f"Обновление проверено. Копии: {saved} и {old}. Для обычной работы запустите start.bat.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("backup", "restore", "update", "diagnostics"))
    parser.add_argument("file", nargs="?", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--config", action="store_true", help="копия настроек без истории")
    parser.add_argument("--yes", action="store_true", help="подтвердить восстановление")
    parser.add_argument("--sha256", help="контрольная сумма архива обновления")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        with nullcontext() if args.command == "diagnostics" else install_lock(root):
            launcher = load_launcher(root)
            cfg = launcher.settings()
            if args.command == "diagnostics":
                report = diagnostics(cfg)
                print(json.dumps(report, ensure_ascii=False, indent=2))
            elif args.command == "backup":
                print(backup(root, launcher, cfg, "config" if args.config else "full"))
            elif args.command == "restore":
                if not args.file or not args.yes:
                    fail("Укажите папку резервной копии и добавьте --yes для восстановления.")
                restore(root, launcher, cfg, args.file.resolve())
            else:
                if not args.file or not args.sha256:
                    fail("Укажите ZIP обновления и его контрольную сумму через --sha256.")
                update(root, launcher, cfg, args.file.resolve(), args.sha256)
    except subprocess.CalledProcessError as exc:
        print(f"Ошибка утилиты PostgreSQL ({exc.returncode}): "
              f"{exc.stderr.decode('utf-8', errors='replace') if exc.stderr else exc}")
        return 1
    except Exception as exc:
        print(f"Ошибка: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
