"""The checks behind the report card.

Each check looks at one thing that tripped me up while self-hosting
Flagsmith, and answers in plain English:

* status: red (needs fixing), amber (worth a look), green (healthy),
  or unknown (Doctor couldn't look);
* line: one sentence saying what's wrong and why it matters;
* steps: how to sort it by hand, when Doctor can't fix it itself;
* fix: the id of a safe fix Doctor can apply once you approve (built next).
"""

from __future__ import annotations

import re
import secrets
import statistics
import time
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urlparse

import requests

from .api import DoctorAPIError, Environment, FlagsmithAdmin
from .docker_info import Container, DockerUnavailable, flagsmith_containers, postgres_setting

RED, AMBER, GREEN, UNKNOWN = "red", "amber", "green", "unknown"


@dataclass
class CheckResult:
    id: str
    title: str  # the problem, shown while it isn't healthy
    ok_title: str  # shown once it's healthy
    status: str
    line: str
    steps: list[str] = field(default_factory=list)
    minutes: int | None = None
    fix: str | None = None
    evidence: list[str] = field(default_factory=list)  # "How Doctor knows"

    @property
    def shown_title(self) -> str:
        return self.ok_title if self.status == GREEN else self.title


@dataclass
class Context:
    base_url: str
    admin: FlagsmithAdmin
    environments: list[Environment]
    containers: list[Container] | None  # None = Docker couldn't be read
    docker_problem: str = ""
    _storage: dict[str, list[dict]] = field(default_factory=dict)
    _running: dict[str, int] = field(default_factory=dict)
    _lookups: list[float] | None = None

    def container(self, role: str) -> Container | None:
        for c in self.containers or []:
            if c.role == role and c.state == "running":
                return c
        for c in self.containers or []:  # fall back to a stopped one
            if c.role == role:
                return c
        return None

    def storage(self, env: Environment) -> list[dict]:
        if env.api_key not in self._storage:
            self._storage[env.api_key] = self.admin.warehouse_connections(env.api_key)
        return self._storage[env.api_key]

    def lookups(self) -> list[float]:
        """Seconds Flagsmith takes to look up an environment it hasn't cached."""
        if self._lookups is None:
            self._lookups = time_uncached_lookups(self.base_url)
        return self._lookups

    def running(self, env: Environment) -> int:
        if env.api_key not in self._running:
            self._running[env.api_key] = self.admin.running_experiments(env.api_key)
        return self._running[env.api_key]


def build_context(admin: FlagsmithAdmin) -> Context:
    try:
        containers, problem = flagsmith_containers(), ""
    except DockerUnavailable as e:
        containers, problem = None, str(e)
    return Context(admin.base_url, admin, admin.environments(), containers, problem)


# --- the checks ----------------------------------------------------------------


def check_login_link(ctx: Context) -> CheckResult:
    r = CheckResult(
        "login", "Login link setting missing", "Login link setting in place", UNKNOWN, "", fix="login"
    )
    here = _host(ctx.base_url)
    # What the command-line login really uses: Flagsmith's own login metadata.
    login_page = _login_page(ctx.base_url)
    if login_page:
        r.evidence.append(f"{ctx.base_url}/.well-known/oauth-authorization-server says the login page is {login_page}")
    api = ctx.container("api")
    frontend = domain = ""
    if api is not None:
        frontend = api.env.get("FLAGSMITH_FRONTEND_URL", "").strip()
        domain = api.env.get("FLAGSMITH_DOMAIN", "").strip()
        r.evidence += [
            f"Container {api.name}: FLAGSMITH_FRONTEND_URL = {frontend or '(not set; Flagsmith falls back to http://localhost:8080)'}",
            f"Container {api.name}: FLAGSMITH_DOMAIN = {domain or '(not set)'}",
        ]
    if login_page and _host(login_page) != here:
        r.status = RED
        r.line = (
            f"The command-line login sends people to {_host(login_page)}, a page that doesn't exist. "
            f"Flagsmith is at {here}."
        )
    elif api is None and not login_page:
        r.line = _cant_see_server(ctx)
    elif api is not None and not frontend:
        r.status = RED
        r.line = (
            "Flagsmith doesn't know its own web address, so the command-line login sends "
            "people to localhost:8080, a page that doesn't exist."
        )
    elif frontend and _host(frontend) != here:
        r.status = AMBER
        r.line = f"Flagsmith thinks its address is {frontend}, but it's running at {ctx.base_url}."
    elif domain and _host(domain) != here:
        r.status = AMBER
        r.line = f"Invite emails link to {domain}, but Flagsmith is at {here}."
    else:
        r.status = GREEN
        r.line = f"Sign-in and invite links open {here}."
    return r


def check_storage(ctx: Context) -> CheckResult:
    r = CheckResult(
        "storage", "Experiment storage switched off", "Experiment storage switched on", UNKNOWN, "", fix="storage"
    )
    off = [e for e in ctx.environments if not ctx.storage(e)]
    r.evidence = [
        f"{e.name}: {len(ctx.storage(e))} storage connection(s), {ctx.running(e)} running experiment(s)"
        for e in ctx.environments
    ]
    losing = [e.name for e in off if ctx.running(e)]
    if losing:
        r.status = RED
        r.line = (
            f"Off in {_names(losing)}, where an experiment is running. Your server has nowhere "
            "to keep its A/B results, so they go missing without any warning."
        )
    elif off:
        r.status = AMBER
        r.line = (
            f"Off in {_names([e.name for e in off])}. Switch it on before you start an A/B test "
            "there, or its results will go missing without any warning."
        )
    else:
        r.status = GREEN
        r.line = "Your server is saving experiment results in every environment."
    return r


def check_ab_results(ctx: Context) -> CheckResult:
    r = CheckResult(
        "ab",
        "A/B test data is going to the cloud, not your server",
        "A/B test data stays on your server",
        UNKNOWN,
        "",
        minutes=5,
        steps=[
            "Open the file in your app where Flagsmith is set up. This is in your app's code, not on the Flagsmith server.",
            f"Add one setting so experiment results go to {ctx.base_url}/api/ instead of the default, "
            "events.api.flagsmith.com. In Python: EventProcessorConfig(events_api_url=...).",
            "Restart your app, then run Doctor again.",
        ],
    )
    live = [e for e in ctx.environments if ctx.running(e)]
    blocked = [e.name for e in live if not ctx.storage(e)]
    silent = [
        e.name for e in live if ctx.storage(e) and not any(c.get("total_events_received") for c in ctx.storage(e))
    ]
    r.evidence = [
        f"{e.name}: {ctx.running(e)} running experiment(s), "
        f"{sum(c.get('total_events_received') or 0 for c in ctx.storage(e))} A/B results received"
        + ("" if ctx.storage(e) else " (no storage)")
        for e in ctx.environments
    ]
    if not live:
        r.status = GREEN
        r.ok_title = "No A/B tests running yet"
        r.line = "Nothing to lose yet. Run Doctor again once an experiment starts."
        r.steps = []
    elif silent:
        r.status = RED
        r.line = (
            f"An experiment is running in {_names(silent)}, but no A/B results have ever reached "
            "your server there, so your app is most likely sending them to Flagsmith's cloud."
        )
    elif blocked:
        r.status = RED
        r.line = (
            f"Fix experiment storage first, then this. Until then, A/B results sent to "
            f"{_names(blocked)} are thrown away."
        )
        r.steps = []
    else:
        r.status = GREEN
        r.line = "Your app is sending A/B results to your own server."
        r.steps = []
    return r


def check_secrets(ctx: Context) -> CheckResult:
    r = CheckResult(
        "secrets",
        "Default secret key and passwords",
        "Secret key and passwords changed",
        UNKNOWN,
        "",
        minutes=10,
        steps=[
            "Open docker-compose.yml, the file that starts Flagsmith.",
            "Replace each “secret” value with a long random one, for example from: "
            "python3 -c \"import secrets; print(secrets.token_urlsafe(50))\"",
            "Change the database password inside the database first, then in the setup file everywhere it appears.",
            "Restart Flagsmith, then run Doctor again.",
        ],
    )
    api = ctx.container("api")
    if api is None:
        r.line = _cant_see_server(ctx)
        return r
    found = []
    pg = ctx.container("postgres")
    r.evidence = [f"Read from the running container {api.name}" + (f" and {pg.name}" if pg else "")]
    if api.env.get("DJANGO_SECRET_KEY", "") in ("", "secret"):
        found.append("the secret key “secret”")
    if api.env.get("WAREHOUSE_CREDENTIALS_SECRET") == "secret":
        found.append("the experiment-storage secret “secret”")
    db_password = urlparse(api.env.get("DATABASE_URL", "")).password
    if db_password == "password" or (pg and pg.env.get("POSTGRES_PASSWORD") == "password"):
        found.append("the database password “password”")
    open_ports = sorted({port for c in ctx.containers or [] for ip, port in c.published if ip in ("", "0.0.0.0", "::")})
    if found and open_ports:
        r.status = RED
        r.line = (
            f"Your setup still uses {_names(found)} it came with, and Flagsmith is open to every network "
            f"(port {', '.join(open_ports)}), so anyone nearby could use them."
        )
        r.evidence.append(f"Ports open to every network: {', '.join(open_ports)}")
    elif found:
        r.status = AMBER
        r.line = (
            f"Your setup still uses {_names(found)} it came with. Only this computer can reach Flagsmith, "
            "so this is worth fixing before anyone else can."
        )
    else:
        r.status = GREEN
        r.line = "None of the default secrets or passwords are in use."
        r.steps = []
    return r


def check_network(ctx: Context) -> CheckResult:
    r = CheckResult(
        "network",
        "Open to every network, not only this computer",
        "Only this computer can reach Flagsmith",
        UNKNOWN,
        "",
        fix="network",
    )
    if ctx.containers is None:
        r.line = _cant_see_server(ctx)
        return r
    open_ports = sorted(
        {port for c in ctx.containers for ip, port in c.published if ip in ("", "0.0.0.0", "::")}
    )
    r.evidence = [
        f"{c.name} publishes " + ", ".join(f"{ip or '0.0.0.0'}:{port}" for ip, port in c.published)
        for c in ctx.containers
        if c.published
    ]
    if open_ports:
        r.status = AMBER
        ports = ", ".join(open_ports)
        r.line = f"Anyone on your network could reach Flagsmith on port {ports}, including the admin page."
    else:
        r.status = GREEN
        r.line = "Flagsmith only answers this computer."
    return r


def check_services(ctx: Context) -> CheckResult:
    r = CheckResult(
        "services", "A Flagsmith service didn't start", "Every Flagsmith service started", UNKNOWN, ""
    )
    try:
        healthy = requests.get(f"{ctx.base_url}/health/", timeout=5).status_code == 200
    except requests.RequestException:
        healthy = False
    if ctx.containers is None:
        r.status = GREEN if healthy else RED
        r.line = ("The web server answers. " if healthy else "The web server isn't answering. ") + _cant_see_server(ctx)
        return r
    problems = []
    r.evidence = [f"GET {ctx.base_url}/health/ → {'200' if healthy else 'no answer'}"] + [
        f"{c.name} ({c.role}): {c.state}" + (f", {c.health}" if c.health else "") + (f", exit code {c.exit_code}" if c.state == "exited" else "")
        for c in ctx.containers
    ]
    migrate = ctx.container("migrate")
    if migrate and migrate.state == "exited" and migrate.exit_code != 0:
        problems.append(
            "the database setup step failed, so the web server is waiting for it and will never start"
        )
    api = ctx.container("api")
    if api is None or api.state != "running":
        state = api.state if api else "missing"
        problems.append(f"the web server isn't running (it's {state})")
    elif api.health == "unhealthy" or not healthy:
        problems.append("the web server is running but not answering")
    uses_processor = api is not None and api.env.get("TASK_RUN_METHOD") == "TASK_PROCESSOR"
    processor = ctx.container("task-processor")
    if uses_processor and (processor is None or processor.state != "running"):
        problems.append("the helper service isn't running, so A/B results are never filed")
    pg = ctx.container("postgres")
    if pg is not None and pg.state != "running":
        problems.append("the database isn't running")
    if problems:
        r.status = RED
        r.line = _sentence(problems)
    else:
        parts = ["the web server", "the database"] + (["the helper service"] if uses_processor else [])
        r.status = GREEN
        r.line = f"{_sentence(parts, capital=True)} {'are' if len(parts) > 1 else 'is'} all running."
    return r


ISSUE_9132 = "https://github.com/Flagsmith/flagsmith/issues/9132"
PR_9142 = "https://github.com/Flagsmith/flagsmith/pull/9142"
ISSUE_9013 = "https://github.com/Flagsmith/flagsmith/issues/9013"
SDK_TIMEOUT_SECONDS = 3  # Flagsmith Python SDK 6.7: EVENTS_REQUEST_TIMEOUT_SECONDS
PROBES = 3
PROBE_TIMEOUT = 30  # seconds; a busy server right after a restart has taken 12 s
SLOW, VERY_SLOW = 0.3, 1.0  # seconds; without JIT the lookup took about 0.01s on the author's test server
NEWEST_POSTGRES = {15: 20}  # newest minor release per major version known when this was written (Nov 2026)


def time_uncached_lookups(base_url: str) -> list[float]:
    """Time the lookup behind Flagsmith issue #9132.

    Flagsmith looks an environment up in the database whenever it hasn't
    cached it. A made-up key is never cached, so each request below runs that
    lookup. Flagsmith answers 403 and nothing changes.
    """
    times = []
    for _ in range(PROBES):
        key = f"doctor-probe-{secrets.token_hex(4)}"
        start = time.monotonic()
        requests.get(f"{base_url}/api/v1/flags/", headers={"X-Environment-Key": key}, timeout=PROBE_TIMEOUT)
        times.append(time.monotonic() - start)
    return times


def check_database_speed(ctx: Context) -> CheckResult:
    r = CheckResult(
        "database",
        "Slow database lookups can drop A/B results",
        "Database lookups are quick",
        UNKNOWN,
        "",
        fix="database",
    )
    try:
        times = ctx.lookups()
    except requests.RequestException as e:
        r.line = (
            "Flagsmith didn't answer in time, so Doctor couldn't time the lookup. "
            "If it just restarted, check again in a minute."
        )
        r.evidence = [f"GET {ctx.base_url}/api/v1/flags/ with a made-up key: {type(e).__name__}"]
        r.fix = None
        return r
    typical = statistics.median(times)
    pg = ctx.container("postgres")
    jit = postgres_setting(pg, "jit") if pg is not None and pg.state == "running" else None
    r.evidence = [
        f"Timed {len(times)} requests with a made-up environment key, each one an uncached lookup: "
        + ", ".join(f"{t:.2f}s" for t in times),
        "Postgres JIT setting: " + (jit or "couldn't read it (Doctor needs Docker for this)"),
        f"The Flagsmith Python SDK (6.7) gives up sending A/B results after {SDK_TIMEOUT_SECONDS} seconds, "
        "then tries twice more",
        f"Flagsmith issue: {ISSUE_9132}",
        f"Proposed fix in Flagsmith: {PR_9142}",
    ]
    slowest = max(times)
    r.evidence.append(
        "For reference: on the Doctor author's test server (official setup, JIT on), this lookup took "
        "up to 4.5 s soon after a restart, past the SDK's limit"
    )
    if typical < SLOW:
        r.status = GREEN
        r.line = (
            f"When Flagsmith hasn't cached an environment, looking it up takes {typical:.2f} s, "
            f"well inside the SDK's {SDK_TIMEOUT_SECONDS} s limit."
        )
        r.fix = None
        return r
    timing = (
        f"When Flagsmith hasn't cached an environment, looking it up takes {typical:.1f} s "
        f"(slowest: {slowest:.1f} s). The SDK gives up sending an A/B result at {SDK_TIMEOUT_SECONDS} s."
    )
    if jit == "on" and typical >= VERY_SLOW:
        r.status = RED
        r.line = (
            f"{timing} On a busier server, or right after a database restart, results get sent twice or "
            "lost, and it looks like a bug in your app. The cause is the database's JIT setting, on by "
            "default in the official setup (Flagsmith issue #9132)."
        )
        return r
    r.status = AMBER
    if jit == "on":
        r.line = f"{timing} The database's JIT setting is on (Flagsmith issue #9132); turning it off speeds this up."
    else:
        r.fix = None
        known = "JIT is off, so" if jit == "off" else "Doctor couldn't read the JIT setting, so"
        r.line = f"{timing} {known} the cause isn't the one Doctor knows how to fix (Flagsmith issue #9132)."
    return r


def check_versions(ctx: Context) -> CheckResult:
    r = CheckResult(
        "versions",
        "Software versions could drift or are out of date",
        "Software versions pinned and up to date",
        UNKNOWN,
        "",
        minutes=10,
    )
    if ctx.containers is None:
        r.line = _cant_see_server(ctx)
        return r
    problems, steps = [], []
    floating = sorted({c.image for c in ctx.containers if c.role != "postgres" and _tag(c.image) in ("", "latest")})
    if floating:
        problems.append(
            "Flagsmith runs from the “latest” image, so a restart can quietly move you to a new version"
        )
        steps.append(
            "In docker-compose.yml, replace “:latest” on each Flagsmith image with the version you run "
            "now (shown under How Doctor knows), and upgrade on purpose."
        )
    pg = ctx.container("postgres")
    if pg is not None:
        m = re.match(r"(\d+)\.(\d+)", _tag(pg.image))
        if m and int(m.group(1)) in NEWEST_POSTGRES and int(m.group(2)) < NEWEST_POSTGRES[int(m.group(1))]:
            newest = f"{m.group(1)}.{NEWEST_POSTGRES[int(m.group(1))]}"
            problems.append(f"the database is Postgres {m.group(1)}.{m.group(2)}, and {newest} has security fixes it lacks")
            steps.append(
                f"Back up the database, then change the image to postgres:{newest}-alpine and restart. "
                "Minor updates like this keep your data as it is."
            )
    r.evidence = [f"{c.name}: image {c.image}" for c in ctx.containers] + [
        f"Running Flagsmith reports version {_running_version(ctx.base_url) or 'unknown'}",
        f"Raised in Flagsmith issue: {ISSUE_9013}",
    ]
    if problems:
        r.status = AMBER
        r.line = " ".join(p[0].upper() + p[1:] + "." for p in problems)
        r.steps = steps + ["Run Doctor again."]
    else:
        r.status = GREEN
        r.line = "Flagsmith and its database run pinned, current versions."
    return r


# Things on the server that quietly break experiments come first.
CHECKS: list[Callable[[Context], CheckResult]] = [
    check_database_speed,
    check_storage,
    check_ab_results,
    check_login_link,
    check_secrets,
    check_network,
    check_services,
    check_versions,
]


CHECK_IDS = {
    check_database_speed: "database", check_storage: "storage", check_ab_results: "ab",
    check_login_link: "login", check_secrets: "secrets", check_network: "network",
    check_services: "services", check_versions: "versions",
}


def run_checks(ctx: Context) -> list[CheckResult]:
    results = []
    for check in CHECKS:
        try:
            results.append(check(ctx))
        except (DoctorAPIError, requests.RequestException) as e:
            name = check.__name__.removeprefix("check_").replace("_", " ")
            # Keep the check's own id, so a fix's after screen still finds it.
            results.append(CheckResult(CHECK_IDS.get(check, name), f"Couldn't check {name}", "", UNKNOWN, str(e)))
    return results


def verdict(results: list[CheckResult]) -> tuple[str, str]:
    """The headline and the line under it, as on the report card."""
    red = sum(r.status == RED for r in results)
    amber = sum(r.status == AMBER for r in results)
    if red:
        extra = f", and {amber} {'is' if amber == 1 else 'are'} worth a look" if amber else ""
        return "Not yet.", f"{red} {'thing needs' if red == 1 else 'things need'} fixing first{extra}."
    if amber:
        return "Almost.", f"Nothing is broken. {amber} {'thing is' if amber == 1 else 'things are'} worth tidying up before real people use it."
    return "Ready.", "Everything checks out. You're good to go live."


# --- helpers -------------------------------------------------------------------


def _tag(image: str) -> str:
    name = image.rsplit("/", 1)[-1]
    return name.split(":", 1)[1] if ":" in name else ""


def _running_version(base_url: str) -> str:
    try:
        return requests.get(f"{base_url}/version/", timeout=5).json().get("image_tag", "")
    except (requests.RequestException, ValueError, AttributeError):
        return ""


def _host(url: str) -> str:
    return urlparse(url if "//" in url else f"//{url}").netloc


def _login_page(base_url: str) -> str:
    try:
        res = requests.get(f"{base_url}/.well-known/oauth-authorization-server", timeout=5)
        return res.json().get("authorization_endpoint", "") if res.status_code == 200 else ""
    except (requests.RequestException, ValueError):
        return ""


def _names(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _sentence(parts: list[str], capital: bool = False) -> str:
    text = _names(parts)
    text = text[0].upper() + text[1:]
    return text if capital else text + "."


def _cant_see_server(ctx: Context) -> str:
    return f"Doctor couldn't look inside your server. {ctx.docker_problem}".strip()
