"""Approve-to-fix: the safe fixes Doctor can apply for you.

Every fix works in three steps, and nothing changes before the second:

1. ``plan``: say exactly what will change, what stays the same and how long
   it takes, in plain English (plus the technical detail, on request);
2. ``apply``: make the change, after saving what's needed to undo it;
3. ``undo``: put things back the way they were.

Fixes that edit the setup file copy it first, next to the original, and
restart Flagsmith with ``docker compose up -d``. Undo restores that copy.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import requests

from .api import DoctorAPIError
from .checks import Context

UNDO_DIR = Path.home() / ".flagsmith-doctor" / "undo"
MARK = "# added by Flagsmith Doctor"


DOWNTIME = "Flagsmith will be offline for about 30 seconds while it restarts. Everyone will need to sign in again."


class FixError(Exception):
    pass


@dataclass
class Change:
    label: str
    before: str
    after: str


@dataclass
class FixPlan:
    id: str
    title: str
    summary: str
    changes: list[Change]
    same: list[str]
    time: str
    tech: str
    restarts: bool = False
    preview_label: str = ""  # e.g. "In docker-compose.yml, this line will be added:"
    preview: list[str] = field(default_factory=list)  # the exact change, shown before Approve
    downtime: str = ""  # shown as a warning before Approve
    data: dict = field(default_factory=dict)  # what apply() needs


# --- plans -----------------------------------------------------------------------


def plan_fix(fix_id: str, ctx: Context) -> FixPlan:
    planners = {"storage": _plan_storage, "login": _plan_login, "network": _plan_network}
    if fix_id not in planners:
        raise FixError(f"Doctor has no fix called {fix_id!r}. Fixes: {', '.join(planners)}.")
    return planners[fix_id](ctx)


def _plan_storage(ctx: Context) -> FixPlan:
    off = [e for e in ctx.environments if not ctx.storage(e)]
    if not off:
        raise FixError("Experiment storage is already on in every environment.")
    names = " and ".join(e.name for e in off)
    return FixPlan(
        id="storage",
        title="Experiment storage switched off",
        summary=f"Switch on experiment storage in {names}, using Flagsmith's own database.",
        changes=[Change(f"Experiment storage ({e.name})", "Off", "On, kept in Flagsmith's own database") for e in off],
        same=["Your switches and their settings", "Everyone stays signed in", "Your app keeps working the whole time"],
        time="Takes a few seconds. No restart needed.",
        preview_label="Doctor will make this call to your Flagsmith's API:",
        preview=[
            f'POST /api/v1/environments/{e.api_key}/warehouse-connections/  '
            '{"warehouse_type": "postgres", "config": {"source": "flagsmith_database"}}'
            for e in off
        ],
        tech="\n".join(
            f'POST /api/v1/environments/{e.api_key}/warehouse-connections/  '
            '{"warehouse_type": "postgres", "config": {"source": "flagsmith_database"}}'
            for e in off
        ),
        data={"environments": [{"name": e.name, "key": e.api_key} for e in off]},
    )


def _plan_login(ctx: Context) -> FixPlan:
    api = ctx.container("api")
    if api is None:
        raise FixError("Doctor can't see the Flagsmith web server in Docker, so it can't change its settings.")
    current = api.env.get("FLAGSMITH_FRONTEND_URL", "")
    if current.rstrip("/") == ctx.base_url.rstrip("/"):
        raise FixError("The login link setting is already right.")
    path = _compose_file(api)
    text = path.read_text()
    new_text = set_compose_env(text, "FLAGSMITH_FRONTEND_URL", ctx.base_url)
    return FixPlan(
        id="login",
        title="Login link setting missing",
        summary="Tell Flagsmith its own web address, so the command-line login and sign-in links open the right page.",
        changes=[Change("Flagsmith's own web address", current or "Not set (falls back to localhost:8080)", ctx.base_url)],
        same=["Your switches and their settings", "Your experiments and their results", "Your users' accounts"],
        time="Takes about 30 seconds.",
        tech=f"{path}\n" + _diff(text, new_text),
        restarts=True,
        preview_label=_preview_label(path, text, new_text),
        preview=_diff(text, new_text).splitlines(),
        downtime=DOWNTIME,
        data={"file": str(path), "new_text": new_text, "project": api.compose_project},
    )


def _plan_network(ctx: Context) -> FixPlan:
    api = ctx.container("api")
    if api is None:
        raise FixError("Doctor can't see the Flagsmith web server in Docker, so it can't change its settings.")
    path = _compose_file(api)
    text = path.read_text()
    new_text = limit_ports(text)
    if new_text == text:
        raise FixError("Doctor couldn't find any open ports in the setup file to limit.")
    return FixPlan(
        id="network",
        title="Open to every network, not only this computer",
        summary=(
            "Make Flagsmith answer only this computer. Apps on other machines will no longer reach it, "
            "so only do this if everything runs here or goes through a web proxy."
        ),
        changes=[Change("Who can reach Flagsmith directly", "Anyone on your network", "Only this computer")],
        same=["Your switches and their settings", "Your experiments and their results", f"{_host(ctx.base_url)} keeps working on this computer"],
        time="Takes about 30 seconds.",
        tech=f"{path}\n" + _diff(text, new_text),
        restarts=True,
        preview_label=_preview_label(path, text, new_text),
        preview=_diff(text, new_text).splitlines(),
        downtime=DOWNTIME,
        data={"file": str(path), "new_text": new_text, "project": api.compose_project},
    )


# --- apply and undo --------------------------------------------------------------


def apply_fix(plan: FixPlan, ctx: Context) -> str:
    """Make the change. Returns a plain-English line saying what was done."""
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    if plan.id == "storage":
        made = []
        for env in plan.data["environments"]:
            conn = ctx.admin.request(
                "POST",
                f"environments/{env['key']}/warehouse-connections/",
                {"warehouse_type": "postgres", "config": {"source": "flagsmith_database"}},
            )
            made.append({"key": env["key"], "id": conn["id"]})
            _save_undo(plan.id, {"kind": "storage", "connections": made})
        return "Experiment storage is now on in " + " and ".join(e["name"] for e in plan.data["environments"]) + "."

    path = Path(plan.data["file"])
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.doctor-backup-{stamp}")
    shutil.copy2(path, backup)
    _save_undo(plan.id, {
        "kind": "compose", "file": str(path), "backup": str(backup), "project": plan.data["project"],
        "applied": plan.data["new_text"],
    })
    path.write_text(plan.data["new_text"])
    _restart(path, plan.data["project"], ctx.base_url)
    return f"Done. Your old setup file is saved as {backup.name}."


def undo_fix(fix_id: str, ctx: Context) -> str:
    record = _load_undo(fix_id)
    if record["kind"] == "storage":
        for conn in record["connections"]:
            try:
                ctx.admin.request("DELETE", f"environments/{conn['key']}/warehouse-connections/{conn['id']}/")
            except DoctorAPIError as e:
                if e.status != 404:
                    raise
        _undo_path(fix_id).unlink()
        return "Experiment storage is back the way it was."
    path, backup = Path(record["file"]), Path(record["backup"])
    if not backup.exists():
        raise FixError(f"The saved copy {backup} is gone, so Doctor can't undo this.")
    if path.read_text() != record["applied"]:
        raise FixError(
            f"Your setup file has changed since this fix, so undoing it would also throw those changes away. "
            f"Doctor left it alone. The copy from before the fix is {backup}."
        )
    shutil.copy2(backup, path)
    _restart(path, record["project"], ctx.base_url)
    _undo_path(fix_id).unlink()
    return f"Your setup file is back the way it was (restored from {backup.name})."


def can_undo(fix_id: str) -> bool:
    return _undo_path(fix_id).exists()


def plan_json(plan: FixPlan) -> dict:
    data = asdict(plan)
    data.pop("data")
    return data


# --- editing the setup file ----------------------------------------------------


def set_compose_env(text: str, key: str, value: str) -> str:
    """Set an environment variable for every Flagsmith service in a compose file.

    Updates the key where it already is; otherwise adds it right after
    FLAGSMITH_DOMAIN or DJANGO_SECRET_KEY, matching that line's style (the
    official file keeps these in one shared block that every service uses).
    """
    lines = text.splitlines(keepends=True)
    mapping = re.compile(rf"^(\s*){key}:\s*.*$")
    listed = re.compile(rf"^(\s*-\s*){key}=.*$")
    for i, line in enumerate(lines):
        if m := mapping.match(line.rstrip("\n")):
            lines[i] = f"{m.group(1)}{key}: {value} {MARK}\n"
            return "".join(lines)
        if m := listed.match(line.rstrip("\n")):
            lines[i] = f"{m.group(1)}{key}={value} {MARK}\n"
            return "".join(lines)
    for anchor in ("FLAGSMITH_DOMAIN", "DJANGO_SECRET_KEY"):
        for i, line in enumerate(lines):
            if m := re.match(rf"^(\s*){anchor}:", line):
                lines.insert(i + 1, f"{m.group(1)}{key}: {value} {MARK}\n")
                return "".join(lines)
            if m := re.match(rf"^(\s*-\s*){anchor}=", line):
                lines.insert(i + 1, f"{m.group(1)}{key}={value} {MARK}\n")
                return "".join(lines)
    raise FixError(
        f"Doctor couldn't find where your setup file keeps Flagsmith's settings, so it didn't change it. "
        f"Add {key}: {value} to the environment of the flagsmith service by hand."
    )


PORT_LINE = re.compile(r"""^(\s*-\s*)(["']?)(?:0\.0\.0\.0:)?(\d+):(\d+)(/\w+)?\2(\s*(?:#.*)?)$""")


def limit_ports(text: str) -> str:
    """Bind every published port to 127.0.0.1 (this computer only)."""
    out = []
    in_ports = False
    ports_indent = 0
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\n")
        indent = len(stripped) - len(stripped.lstrip())
        if re.match(r"^\s*ports:\s*$", stripped):
            in_ports, ports_indent = True, indent
        elif in_ports and stripped.strip() and indent <= ports_indent and not stripped.lstrip().startswith("-"):
            in_ports = False
        if in_ports and (m := PORT_LINE.match(stripped)):
            prefix, quote, host, container, proto, tail = m.groups()
            line = f"{prefix}{quote}127.0.0.1:{host}:{container}{proto or ''}{quote}{tail}\n"
        out.append(line)
    return "".join(out)


# --- helpers -------------------------------------------------------------------


def _compose_file(container) -> Path:
    if len(container.compose_files) != 1:
        raise FixError(
            "Doctor can only change Flagsmith set up from one docker-compose file, "
            f"and this one uses {len(container.compose_files) or 'no'} files."
        )
    path = Path(container.compose_files[0])
    if not path.is_file():
        raise FixError(f"Doctor can't open the setup file at {path}. Run Doctor on the computer that runs Flagsmith.")
    return path


def _restart(path: Path, project: str, base_url: str) -> None:
    cmd = ["docker", "compose", "-f", str(path)] + (["-p", project] if project else []) + ["up", "-d"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if out.returncode != 0:
        raise FixError("Flagsmith didn't restart cleanly: " + (out.stderr.strip()[-400:] or "no details"))
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            if requests.get(f"{base_url}/health/", timeout=3).status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(2)
    raise FixError("Flagsmith restarted but isn't answering yet. Give it a minute, then run Doctor again.")


def _preview_label(path: Path, old: str, new: str) -> str:
    diff = _diff(old, new).splitlines()
    added = sum(line.startswith("+") for line in diff)
    removed = sum(line.startswith("-") for line in diff)
    if removed:
        return f"In {path.name}, {'this line changes' if added == 1 else 'these lines change'} (− before, + after):"
    return f"In {path.name}, {'this line will be added' if added == 1 else 'these lines will be added'}:"


def _diff(old: str, new: str) -> str:
    import difflib

    lines = difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0)
    return "\n".join(line for line in lines if not line.startswith(("---", "+++", "@@")))


def _host(url: str) -> str:
    return url.split("://", 1)[-1].rstrip("/")


def _undo_path(fix_id: str) -> Path:
    return UNDO_DIR / f"{fix_id}.json"


def _save_undo(fix_id: str, record: dict) -> None:
    _undo_path(fix_id).write_text(json.dumps(record, indent=2))


def _load_undo(fix_id: str) -> dict:
    path = _undo_path(fix_id)
    if not path.exists():
        raise FixError(f"There's nothing to undo for {fix_id!r}.")
    return json.loads(path.read_text())
