"""Setup-file edits, tested on the official Flagsmith docker-compose.yml."""

from __future__ import annotations

from pathlib import Path

import pytest

from flagsmith_doctor import fixes
from flagsmith_doctor.fixes import FixError, limit_ports, set_compose_env, turn_off_jit

UPSTREAM = (Path(__file__).parent / "fixtures" / "upstream-docker-compose.yml").read_text()


def test_frontend_url_added_to_the_shared_settings_block():
    new = set_compose_env(UPSTREAM, "FLAGSMITH_FRONTEND_URL", "http://localhost:8000")
    lines = new.splitlines()
    i = next(n for n, line in enumerate(lines) if line.lstrip().startswith("FLAGSMITH_DOMAIN:"))
    assert lines[i + 1] == "  FLAGSMITH_FRONTEND_URL: http://localhost:8000 # added by Flagsmith Doctor"
    assert len(lines) == len(UPSTREAM.splitlines()) + 1  # nothing else touched


def test_existing_value_is_replaced_not_duplicated():
    once = set_compose_env(UPSTREAM, "FLAGSMITH_FRONTEND_URL", "http://a:8000")
    twice = set_compose_env(once, "FLAGSMITH_FRONTEND_URL", "http://b:8000")
    assert twice.count("FLAGSMITH_FRONTEND_URL") == 1 and "http://b:8000" in twice


def test_list_style_environment():
    text = "services:\n  flagsmith:\n    environment:\n      - FLAGSMITH_DOMAIN=localhost:8000\n"
    new = set_compose_env(text, "FLAGSMITH_FRONTEND_URL", "http://localhost:8000")
    assert "      - FLAGSMITH_FRONTEND_URL=http://localhost:8000 # added by Flagsmith Doctor\n" in new


def test_refuses_when_settings_block_is_unknown():
    with pytest.raises(FixError):
        set_compose_env("services:\n  web:\n    image: x\n", "FLAGSMITH_FRONTEND_URL", "http://x")


def test_ports_limited_to_this_computer():
    new = limit_ports(UPSTREAM)
    assert "      - 127.0.0.1:8000:8000\n" in new and "      - 127.0.0.1:8001:8000\n" in new
    assert "- 8000:8000" not in new
    assert limit_ports(new) == new  # running it again changes nothing


@pytest.mark.parametrize(
    "line, expected",
    [
        ('      - "8000:8000"\n', '      - "127.0.0.1:8000:8000"\n'),
        ("      - 0.0.0.0:8000:8000 # web\n", "      - 127.0.0.1:8000:8000 # web\n"),
        ("      - 5432:5432/tcp\n", "      - 127.0.0.1:5432:5432/tcp\n"),
    ],
)
def test_port_line_styles(line, expected):
    assert limit_ports(f"services:\n  x:\n    ports:\n{line}") == f"services:\n  x:\n    ports:\n{expected}"


def test_only_port_lists_are_touched():
    text = "services:\n  x:\n    command:\n      - 8000:8000\n"
    assert limit_ports(text) == text


def test_undo_refuses_after_later_edits(tmp_path, monkeypatch):
    monkeypatch.setattr(fixes, "UNDO_DIR", tmp_path / "undo")
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(UPSTREAM)
    plan = fixes.FixPlan(
        "network", "t", "s", [], [], "", "", restarts=True,
        data={"file": str(compose), "new_text": limit_ports(UPSTREAM), "project": "flagsmith"},
    )
    monkeypatch.setattr(fixes, "_restart", lambda *a: None)
    ctx = type("Ctx", (), {"base_url": "http://localhost:8000"})()
    fixes.apply_fix(plan, ctx)
    assert "127.0.0.1:8000:8000" in compose.read_text()
    backups = list(tmp_path.glob("docker-compose.yml.doctor-backup-*"))
    assert len(backups) == 1 and backups[0].read_text() == UPSTREAM

    compose.write_text(compose.read_text() + "# my own edit\n")
    with pytest.raises(FixError, match="changed since this fix"):
        fixes.undo_fix("network", ctx)

    compose.write_text(limit_ports(UPSTREAM))  # put it back to what the fix wrote
    fixes.undo_fix("network", ctx)
    assert compose.read_text() == UPSTREAM and not fixes.can_undo("network")


def test_preview_names_the_exact_lines():
    new = limit_ports(UPSTREAM)
    label = fixes._preview_label(Path("docker-compose.yml"), UPSTREAM, new)
    diff = fixes._diff(UPSTREAM, new).splitlines()
    assert label.startswith("In docker-compose.yml, these lines change")
    assert "-      - 8000:8000" in diff and "+      - 127.0.0.1:8000:8000" in diff
    added = set_compose_env(UPSTREAM, "FLAGSMITH_FRONTEND_URL", "http://localhost:8000")
    assert fixes._preview_label(Path("docker-compose.yml"), UPSTREAM, added) == "In docker-compose.yml, this line will be added:"


def test_jit_turned_off_in_the_database_service_only():
    new = turn_off_jit(UPSTREAM)
    lines = new.splitlines()
    i = lines.index("    image: postgres:15.5-alpine")
    assert lines[i + 1] == '    command: ["postgres", "-c", "jit=off"] # added by Flagsmith Doctor'
    assert len(lines) == len(UPSTREAM.splitlines()) + 1


def test_jit_fix_leaves_an_existing_command_alone():
    with pytest.raises(FixError, match="already has its own start command"):
        turn_off_jit(turn_off_jit(UPSTREAM))


def test_storage_undo_warns_about_results_stored_since(tmp_path, monkeypatch):
    monkeypatch.setattr(fixes, "UNDO_DIR", tmp_path)
    fixes._save_undo("storage", {"kind": "storage", "connections": [{"key": "k", "id": 4, "name": "Production"}]})
    admin = type("A", (), {"warehouse_connections": lambda self, key: [{"id": 4, "total_events_received": 12}]})()
    ctx = type("Ctx", (), {"admin": admin})()
    warning = fixes.undo_warning("storage", ctx)
    assert "12 A/B results have been stored since the fix. They are kept" in warning
    assert "Production" in warning and "thrown away" in warning
