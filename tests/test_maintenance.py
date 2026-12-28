"""Проверки восстановления Windows-комплекта на временных каталогах."""

import json

import pytest

from offline import maintenance


@pytest.fixture
def kit(tmp_path, monkeypatch):
    root = tmp_path / "kit"
    cluster = root / "data/postgres"
    (cluster / "base").mkdir(parents=True)
    (cluster / "global").mkdir()
    (cluster / "global/pg_control").write_bytes(b"synthetic control")
    (cluster / "PG_VERSION").write_bytes(b"16")
    (cluster / "base/synthetic").write_bytes(b"original")
    (root / ".env").write_bytes(b"PORT=1")
    (root / "app").mkdir()
    (root / "app/__init__.py").write_bytes(b'__version__ = "1.7.0"\n')
    monkeypatch.setattr(maintenance, "stopped", lambda *args: None)
    return root


def test_legacy_empty_copy_rejected_before_moving_state(kit):
    saved = maintenance.job_dir(kit, "full")
    (saved / "manifest.json").write_text(json.dumps({
        "format": 1, "mode": "full", "postgres_files": maintenance.compatibility(kit),
    }), encoding="utf-8")
    with pytest.raises(RuntimeError, match="файлы кластера"):
        maintenance.restore(kit, None, {}, saved)
    assert (kit / ".env").read_bytes() == b"PORT=1"
    assert (kit / "data/postgres/base/synthetic").read_bytes() == b"original"
    assert not list((kit / "backups").glob("before-restore-*"))


@pytest.mark.parametrize("damage", ["none", "payload", "env"])
def test_cold_restore_checks_inventory_before_moving_state(kit, damage):
    saved = maintenance.backup(kit, None, {}, "full")
    (kit / "data/postgres/base/synthetic").write_bytes(b"active")
    if damage == "payload":
        (saved / "data/postgres/base/synthetic").write_bytes(b"broken")
    elif damage == "env":
        (saved / ".env").unlink()
    if damage == "none":
        maintenance.restore(kit, None, {}, saved)
        assert (kit / "data/postgres/base/synthetic").read_bytes() == b"original"
        previous, = (kit / "backups").glob("before-restore-*")
        assert (previous / "data/postgres/base/synthetic").read_bytes() == b"active"
    else:
        with pytest.raises(RuntimeError, match="контрольные суммы"):
            maintenance.restore(kit, None, {}, saved)
        assert (kit / "data/postgres/base/synthetic").read_bytes() == b"active"
    assert (kit / ".env").read_bytes() == b"PORT=1"


def test_failed_update_marks_used_copy_and_rejects_reuse(kit, monkeypatch):
    def stage(archive, expected, target):
        (target / "app").mkdir()
        (target / "app/__init__.py").write_bytes(b'__version__ = "1.7.1"\n')

    def failed_start(root):
        (root / "data/postgres/base/synthetic").write_bytes(b"modified")
        raise RuntimeError("test failed startup")

    monkeypatch.setattr(maintenance, "extract_update", stage)
    monkeypatch.setattr(maintenance, "smoke", failed_start)
    with pytest.raises(RuntimeError, match="test failed startup"):
        maintenance.update(kit, None, {}, None, None)
    saved, = (kit / "backups").glob("full-*")
    assert (saved / "rollback-used.json").is_file()
    with pytest.raises(RuntimeError, match="манифест"):
        maintenance.restore(kit, None, {}, saved)
    assert maintenance.version_tuple(kit) == (1, 7, 0)
    assert (kit / "data/postgres/base/synthetic").read_bytes() == b"original"
    assert (kit / ".env").read_bytes() == b"PORT=1"
