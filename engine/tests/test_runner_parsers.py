"""Tests for output parsers and the unified diff engine."""

from breakpoint.patch_review import make_unified_diff
from breakpoint.runner import build_matrix_specs, escape_test_name_pattern, parse_jest_style, parse_junitxml, parse_tap

TAP_OUTPUT = """\
TAP version 13
# Subtest: test charge is recorded
ok 1 - test charge is recorded
  ---
  duration_ms: 12.34
  ...
# Subtest: test expected total
not ok 2 - test expected total
  ---
  duration_ms: 3.21
  error: 'expected 12 to equal 7'
  ...
1..2
"""

JUNIT_OUTPUT = """\
<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" errors="0" failures="1" tests="2">
    <testcase classname="tests.test_ledger_flow" name="test_charge_is_recorded" time="0.001"/>
    <testcase classname="tests.test_ledger_flow" name="test_expected_total" time="0.002">
      <failure message="assert 12.0 == 7">assert (5+7) == 7</failure>
    </testcase>
  </testsuite>
</testsuites>
"""


def test_parse_tap_spec_and_classic():
    mixed = "✔ test a (1.5ms)\n✖ test b (2.0ms)\n" + TAP_OUTPUT
    tests = parse_tap(mixed)
    by_name = {test["name"]: test["status"] for test in tests}
    assert by_name["test a"] == "passed"
    assert by_name["test b"] == "failed"
    assert by_name["test charge is recorded"] == "passed"
    assert by_name["test expected total"] == "failed"


def test_parse_tap_does_not_borrow_next_test_diagnostics():
    output = """ok 1 - first
not ok 2 - second
  ---
  duration_ms: 7
  error: 'second failed'
  ...
"""
    first, second = parse_tap(output)
    assert first["durationMs"] is None
    assert first["error"] is None
    assert second["durationMs"] == 7
    assert second["error"] == "second failed"


def test_parse_tap_keeps_results_with_invalid_durations():
    output = "✔ first (1.2.3ms)\nnot ok 1 - second\n  duration_ms: ..\n"

    first, second = parse_tap(output)
    assert (first["status"], first["durationMs"]) == ("passed", None)
    assert (second["status"], second["durationMs"]) == ("failed", None)


def test_parse_tap_recognizes_only_complete_directives():
    output = "not ok 1 - pending # skip reason\nok 2 - runs # SKIPPED marker\n"
    pending, runs = parse_tap(output)
    assert (pending["name"], pending["status"]) == ("pending", "skipped")
    assert (runs["name"], runs["status"]) == ("runs # SKIPPED marker", "passed")


def test_parse_tap_reads_complete_duration_values():
    output = "ok 1 - fast\n  duration_ms: 1.2e-3\nok 2 - invalid\n  duration_ms: 12ms\n"
    fast, invalid = parse_tap(output)
    assert fast["durationMs"] == 0.0012
    assert invalid["durationMs"] is None


def test_reporters_preserve_unicode_test_names():
    assert [test["name"] for test in parse_tap("ok 1 - café\nok 2 - 日本語\n")] == ["café", "日本語"]
    assert parse_jest_style("✓ café\x07")[0]["name"] == "café"
    assert parse_junitxml('<testcase name="日本語"/>')[0]["name"] == "日本語"


def test_parse_junitxml():
    tests = parse_junitxml(JUNIT_OUTPUT)
    assert tests[0]["name"] == "test_charge_is_recorded"
    assert tests[0]["status"] == "passed"
    assert tests[1]["status"] == "failed"
    assert "12.0" in (tests[1].get("error") or "")
    assert tests[1]["durationMs"] == 2.0


def test_parse_jest_style():
    tests = parse_jest_style("✓ passing test\n✕ broken test\n")
    assert tests == [
        {"name": "passing test", "status": "passed"},
        {"name": "broken test", "status": "failed"},
    ]


def test_escape_test_name_pattern():
    escaped = escape_test_name_pattern("fails (sometimes)")
    assert escaped == r"fails\ \(sometimes\)" or escaped == r"fails \(sometimes\)"


def test_matrix_specs_pytest_uses_node_ids(py_sample):
    from pathlib import Path
    py_sample["testFiles"] = ["tests/test_ledger_flow.py"]
    shape = {"testFile": "tests/test_ledger_flow.py", "targetTest": "test_expected_total", "predecessorTest": "test_charge_is_recorded"}
    specs = build_matrix_specs(py_sample, shape)
    try:
        labels = [spec["label"] for spec in specs]
        assert labels == [
            "target test in isolation — test_expected_total",
            "predecessor test in isolation — test_charge_is_recorded",
            "file in declared order — tests/test_ledger_flow.py",
            "file again (reproducibility probe) — tests/test_ledger_flow.py",
        ]
        assert "tests/test_ledger_flow.py::test_expected_total" in specs[0]["argv"]
        assert specs[0]["parser"] == "junit"
        junit_paths = [spec.get("junitPath") for spec in specs]
        assert all(junit_paths)
        assert len(set(junit_paths)) == len(specs)
    finally:
        for spec in specs:
            if spec.get("junitPath"):
                Path(spec["junitPath"]).unlink(missing_ok=True)


def test_make_unified_diff_hunks():
    before = "a\nb\nc\n"
    after = "a\nB\nc\n"
    diff = make_unified_diff(before, after, "file.txt")
    assert diff.startswith("--- a/file.txt\n+++ b/file.txt\n")
    assert "-b" in diff and "+B" in diff


def test_parse_junitxml_single_root_testcase():
    single = '<testcase name="standalone_probe" time="0.005"/>'
    tests = parse_junitxml(single)
    assert len(tests) == 1
    assert tests[0]["name"] == "standalone_probe"
    assert tests[0]["status"] == "passed"


def test_discover_files_ignores_lockfiles(tmp_path):
    from breakpoint.discovery import discover_files
    (tmp_path / "yarn.lock").write_text("yarn lock content", encoding="utf-8")
    (tmp_path / "bun.lockb").write_text("bun lock content", encoding="utf-8")
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / "test_sample.py").write_text("def test_ok(): pass", encoding="utf-8")
    result = discover_files(str(tmp_path))
    assert "test_sample.py" in result["testFiles"]
    assert "yarn.lock" not in result["files"]
    assert "bun.lockb" not in result["files"]
    assert "package-lock.json" not in result["files"]


def test_discover_files_ignores_symlinked_tests(tmp_path):
    from breakpoint.discovery import discover_files

    outside = tmp_path.parent / "outside_test.py"
    outside.write_text("def test_outside(): pass", encoding="utf-8")
    (tmp_path / "test_external.py").symlink_to(outside)
    (tmp_path / "test_local.py").write_text("def test_local(): pass", encoding="utf-8")

    result = discover_files(str(tmp_path))
    assert result["testFiles"] == ["test_local.py"]


def test_discover_files_reports_test_list_truncation(tmp_path, monkeypatch):
    from breakpoint import discovery

    monkeypatch.setattr(discovery, "MAX_TEST_FILES", 1)
    (tmp_path / "test_first.py").touch()
    assert not discovery.discover_files(str(tmp_path))["truncated"]

    (tmp_path / "test_second.py").touch()
    result = discovery.discover_files(str(tmp_path))
    assert result["testFiles"] == ["test_first.py"]
    assert result["truncated"]


def test_discover_files_reports_truncation_only_when_files_are_omitted(tmp_path, monkeypatch):
    from breakpoint import discovery

    monkeypatch.setattr(discovery, "MAX_FILES", 1)
    (tmp_path / "a.py").touch()
    (tmp_path / "package-lock.json").touch()
    assert not discovery.discover_files(str(tmp_path))["truncated"]

    (tmp_path / "b.py").touch()
    result = discovery.discover_files(str(tmp_path))
    assert result["files"] == ["a.py"]
    assert result["truncated"]


def test_read_package_json_skips_undecodable_file(tmp_path):
    from breakpoint.discovery import read_package_json

    (tmp_path / "package.json").write_bytes(b"\xff")
    assert read_package_json(str(tmp_path)) == {}


def test_detect_framework_skips_undecodable_requirements(tmp_path):
    from breakpoint.discovery import detect_framework

    (tmp_path / "requirements.txt").write_bytes(b"\xff")
    assert detect_framework(str(tmp_path), {}) == "node"


def test_module_stem_resolution():
    from breakpoint.patch_review import _module_stem
    assert _module_stem("src/billing.py") == "billing"
    assert _module_stem("pkg/__init__.py") == "pkg"
    assert _module_stem("nested/subpkg/__init__.py") == "subpkg"
    assert _module_stem("__init__.py") == "__init__"


def test_make_unified_diff_multiline_hunks():
    before = "line1\nline2\nline3\nline4\n"
    after = "line1\nline2_modified\nline3\nline4\n"
    diff = make_unified_diff(before, after, "example.py")
    assert "@@ -1,5 +1,5 @@" in diff
    assert "-line2\n+line2_modified" in diff


def test_dedupe_tests_prefers_failure():
    from breakpoint.runner import _dedupe_tests
    raw = [
        {"name": "test_cache", "status": "passed", "durationMs": 10},
        {"name": "test_cache", "status": "failed", "durationMs": 12, "error": "timeout"},
        {"name": "test_login", "status": "passed", "durationMs": 5},
    ]
    deduped = _dedupe_tests(raw)
    assert len(deduped) == 2
    cache_test = next(t for t in deduped if t["name"] == "test_cache")
    assert cache_test["status"] == "failed"
    assert cache_test["error"] == "timeout"


def test_dedupe_tests_replaces_subtest_announcement_with_result():
    from breakpoint.runner import _dedupe_tests

    parsed = parse_tap("# Subtest: alpha\nok 1 - alpha\n")
    assert _dedupe_tests(parsed)[0]["status"] == "passed"


def test_make_unified_diff_identical_text():
    diff = make_unified_diff("hello\nworld\n", "hello\nworld\n", "test.txt")
    assert diff == ""


def test_provable_reset_statements_bytes():
    from breakpoint.patch_review import _provable_reset_statements
    fact = {
        "mutableVars": [
            {"name": "raw_buffer", "kind": "let", "initializer": "b''"},
        ]
    }
    stmts = _provable_reset_statements(fact)
    assert stmts == ["raw_buffer = b''"]


def test_parse_junitxml_invalid_time_duration():
    xml = '<testcase name="invalid_time" time="invalid_float"/>'
    tests = parse_junitxml(xml)
    assert len(tests) == 1
    assert tests[0]["name"] == "invalid_time"
    assert tests[0]["durationMs"] == 0.0


def test_parse_junitxml_nonfinite_time_duration():
    for value in ("NaN", "Infinity", "-Infinity"):
        tests = parse_junitxml(f'<testcase name="probe" time="{value}"/>')
        assert tests[0]["durationMs"] == 0.0


def test_execute_run_spec_skips_undecodable_junit_xml(tmp_path, monkeypatch):
    from breakpoint import runner

    junit_path = tmp_path / "results.xml"
    junit_path.write_bytes(b"\xff")
    monkeypatch.setattr(runner, "run_process", lambda **kwargs: {
        "result": {
            "status": "passed", "exitCode": 0, "stdout": "", "stderr": "", "durationMs": 1,
        },
    })
    spec = {
        "label": "pytest run", "argv": ["pytest"], "cwd": str(tmp_path),
        "parser": "junit", "junitPath": str(junit_path),
    }

    run = runner.execute_run_spec({"id": "project_1"}, "investigation_1", spec)
    assert run["status"] == "passed"
    assert run["tests"] == []
    assert not junit_path.exists()


def test_wire_reset_into_test_file_deduplicates_named_imports():
    from breakpoint.patch_review import _wire_reset_into_test_file
    raw = 'import { clearSession, authenticate } from "./session";\n\ntest("demo", () => {});'
    hook_api = {"hook": "beforeEach"}
    result = _wire_reset_into_test_file(raw, "session", "clearSession", "test/demo.test.js", hook_api)
    assert result is not None
    # clearSession was already present; should not be duplicated
    assert result["appliedContent"].count("clearSession") == 2  # 1 in import, 1 in hook call


def test_hook_api_for_vitest_fallback():
    from breakpoint.patch_review import _hook_api_for
    raw = 'import { describe, it } from "vitest";'
    hook_api = _hook_api_for(raw, is_python=False)
    assert hook_api.get("hook") == "beforeEach"

def test_provable_reset_statements_tuple():
    from breakpoint.patch_review import _provable_reset_statements
    fact = {
        "mutableVars": [
            {"name": "items_tuple", "kind": "let", "initializer": "()"},
            {"name": "empty_tuple_call", "kind": "let", "initializer": "tuple()"},
        ]
    }
    stmts = _provable_reset_statements(fact)
    assert stmts == ["items_tuple = ()", "empty_tuple_call = tuple()"]

def test_provable_reset_statements_container_tuple_and_frozenset():
    from breakpoint.patch_review import _provable_reset_statements
    fact = {
        "mutableVars": [
            {"name": "container_tuple", "kind": "container", "initializer": "tuple()"},
            {"name": "container_frozen", "kind": "container", "initializer": "frozenset()"},
            {"name": "let_frozen", "kind": "let", "initializer": "frozenset()"},
        ]
    }
    stmts = _provable_reset_statements(fact)
    assert stmts == [
        "container_tuple = tuple()",
        "container_frozen = frozenset()",
        "let_frozen = frozenset()",
    ]


def test_wire_reset_into_js_test_word_boundary_import():
    from breakpoint.patch_review import _wire_reset_into_test_file
    raw = 'import { resetCache } from "./cache";\n\ntest("demo", () => {});'
    hook_api = {"hook": "beforeEach"}
    result = _wire_reset_into_test_file(raw, "cache", "reset", "test/demo.test.js", hook_api)
    assert result is not None
    first_line = result["appliedContent"].split("\n")[0]
    assert "reset," in first_line and "resetCache" in first_line
