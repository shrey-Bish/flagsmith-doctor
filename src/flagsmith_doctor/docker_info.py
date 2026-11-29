"""Read the Flagsmith containers that are actually running, through Docker.

Doctor reads the live containers instead of the setup file, so it sees the
values the server really uses (anchors and overrides already applied).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field


@dataclass
class Container:
    name: str
    role: str  # api | task-processor | migrate | postgres | other
    state: str  # running | exited | created | restarting ...
    health: str | None
    exit_code: int
    env: dict[str, str] = field(default_factory=dict)
    published: list[tuple[str, str]] = field(default_factory=list)  # (host ip, host port)
    compose_files: list[str] = field(default_factory=list)  # the setup file(s) it was started from
    compose_project: str = ""
    image: str = ""
    compose_service: str = ""
    cmd: list[str] = field(default_factory=list)


class DockerUnavailable(Exception):
    pass


def flagsmith_containers() -> list[Container]:
    """Every container that looks like part of a Flagsmith install."""
    if not shutil.which("docker"):
        raise DockerUnavailable("Docker isn't installed on this computer.")
    ids = _run(["docker", "ps", "-aq"]).split()
    if not ids:
        return []
    found = []
    for c in json.loads(_run(["docker", "inspect", *ids])):
        role = _role(c)
        if role == "other":
            continue
        state = c.get("State", {})
        env = dict(e.split("=", 1) for e in c.get("Config", {}).get("Env", []) if "=" in e)
        published = []
        for bindings in (c.get("HostConfig", {}).get("PortBindings") or {}).values():
            for b in bindings or []:
                published.append((b.get("HostIp", ""), b.get("HostPort", "")))
        labels = c.get("Config", {}).get("Labels") or {}
        files = labels.get("com.docker.compose.project.config_files", "")
        found.append(
            Container(
                name=c.get("Name", "").lstrip("/"),
                role=role,
                state=state.get("Status", "unknown"),
                health=(state.get("Health") or {}).get("Status"),
                exit_code=state.get("ExitCode", 0),
                env=env,
                published=published,
                compose_files=[f for f in files.split(",") if f],
                compose_project=labels.get("com.docker.compose.project", ""),
                image=c.get("Config", {}).get("Image", ""),
                compose_service=labels.get("com.docker.compose.service", ""),
                cmd=list(c.get("Config", {}).get("Cmd") or []),
            )
        )
    return found


def postgres_setting(container: Container, name: str) -> str | None:
    """Ask the running database for one of its settings (e.g. ``jit``)."""
    user = container.env.get("POSTGRES_USER", "postgres")
    try:
        out = subprocess.run(
            ["docker", "exec", container.name, "psql", "-U", user, "-Atc", f"SHOW {name}"],
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _role(c: dict) -> str:
    image = c.get("Config", {}).get("Image", "")
    cmd = " ".join(c.get("Config", {}).get("Cmd") or [])
    service = (c.get("Config", {}).get("Labels") or {}).get("com.docker.compose.service", "")
    if image.startswith("postgres") or service == "postgres":
        return "postgres"
    if "flagsmith/flagsmith" not in image and "flagsmith/flagsmith-api" not in image:
        return "other"
    if "run-task-processor" in cmd:
        return "task-processor"
    if "migrate" in cmd:
        return "migrate"
    return "api"


def _run(cmd: list[str]) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise DockerUnavailable(f"Couldn't ask Docker: {e}") from e
    if out.returncode != 0:
        raise DockerUnavailable(
            "Docker isn't answering. Is it running? (" + (out.stderr.strip() or "no details") + ")"
        )
    return out.stdout
