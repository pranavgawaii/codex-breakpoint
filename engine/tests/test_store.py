import os
import stat
from pathlib import Path
import pytest
from breakpoint.store import empty_store, normalize_store, read_store, write_store, data_file_path
from breakpoint.discovery import detect_framework


def test_empty_store_structure():
    store = empty_store()
    for key in ("projects", "investigations", "runs", "evidence", "comparisons", "patches"):
        assert key in store
        assert isinstance(store[key], list)


def test_normalize_store_handles_legacy_or_malformed():
    raw = {
        "projects": [{"id": "p1", "root": "/tmp/test"}],
        "investigations": [{"id": "inv1", "status": "unknown_status"}],
        "patches": [{"id": "patch1", "status": "unknown"}],
    }
    normalized = normalize_store(raw)
    assert len(normalized["projects"]) == 1
    assert normalized["investigations"][0]["status"] == "open"
    assert normalized["patches"][0]["status"] == "draft"


def test_write_and_read_store_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("BREAKPOINT_DATA_DIR", str(tmp_path))
    from breakpoint import store as store_module
    store_module._directory_cache = str(tmp_path)

    data = empty_store()
    data["projects"].append({
        "id": "proj_roundtrip",
        "name": "Test Project",
        "root": "/tmp/test",
        "trusted": True,
        "framework": "pytest",
        "testFiles": ["tests/test_flow.py"],
    })
    write_store(data)

    loaded = read_store()
    assert len(loaded["projects"]) == 1
    assert loaded["projects"][0]["id"] == "proj_roundtrip"

    # Verify atomic write permissions
    file_stat = os.stat(data_file_path())
    mode = stat.S_IMODE(file_stat.st_mode)
    assert mode == 0o600


def test_read_store_enforces_byte_limit(tmp_path, monkeypatch):
    from breakpoint import store as store_module

    monkeypatch.setattr(store_module, "_directory_cache", str(tmp_path))
    monkeypatch.setattr(store_module, "MAX_STORE_BYTES", 50)
    raw = '{"projects":[],"note":"' + "界" * 15 + '"}'
    assert len(raw) < 50 < len(raw.encode("utf-8"))
    (tmp_path / store_module.STORE_FILE).write_text(raw, encoding="utf-8")

    with pytest.raises(RuntimeError, match="unexpectedly large"):
        read_store()


def test_read_store_reports_invalid_utf8(isolated_store):
    data_file_path().write_bytes(b"\xff")

    with pytest.raises(RuntimeError, match="investigation store is not valid UTF-8"):
        read_store()


def test_write_store_rejects_oversized_update_without_replacing_file(tmp_path, monkeypatch):
    from breakpoint import store as store_module

    monkeypatch.setattr(store_module, "_directory_cache", str(tmp_path))
    write_store(empty_store())
    original = (tmp_path / store_module.STORE_FILE).read_bytes()
    monkeypatch.setattr(store_module, "MAX_STORE_BYTES", len(original) + 1)

    oversized = empty_store()
    oversized["projects"] = [{"id": "p", "root": "/tmp", "name": "x" * 100}]
    with pytest.raises(RuntimeError, match="unexpectedly large"):
        write_store(oversized)

    assert (tmp_path / store_module.STORE_FILE).read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))


def test_detect_framework_vitest_config(tmp_path):
    (tmp_path / "vitest.config.ts").write_text("export default {}", encoding="utf-8")
    fw = detect_framework(str(tmp_path), {})
    assert fw == "vitest"


def test_detect_framework_prefers_explicit_config_to_metadata(tmp_path):
    (tmp_path / "jest.config.js").touch()
    pkg = {"scripts": {"bench": "vitest bench"}}
    assert detect_framework(str(tmp_path), pkg) == "jest"


def test_detect_framework_handles_toml_dates(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.example]\nrelease-date = 2026-12-11\n[tool.pytest.ini_options]\n",
        encoding="utf-8",
    )
    assert detect_framework(str(tmp_path), {}) == "pytest"


def test_detect_framework_ignores_malformed_scripts_field(tmp_path):
    pkg = {"scripts": ["vitest"], "devDependencies": {"jest": "^29"}}
    assert detect_framework(str(tmp_path), pkg) == "jest"


def test_detect_framework_ignores_malformed_dependency_field(tmp_path):
    pkg = {"dependencies": ["vitest"], "devDependencies": {"jest": "^29"}}
    assert detect_framework(str(tmp_path), pkg) == "jest"


def test_normalize_store_preserves_closed_status():
    from breakpoint.store import normalize_store
    raw = {
        "investigations": [
            {"id": "inv_closed", "status": "closed", "title": "Closed Investigation"}
        ]
    }
    normalized = normalize_store(raw)
    assert len(normalized["investigations"]) == 1
    assert normalized["investigations"][0]["status"] == "closed"
