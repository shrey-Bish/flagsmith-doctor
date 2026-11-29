"""Each check against fake server states, so failure paths are tested
without breaking a real Flagsmith."""

from __future__ import annotations

import pytest

from flagsmith_doctor import checks
from flagsmith_doctor.api import Environment
from flagsmith_doctor.checks import AMBER, GREEN, RED, UNKNOWN, Context, verdict
from flagsmith_doctor.docker_info import Container

URL = "http://localhost:8000"
DEV = Environment(1, "Development", "dev-key", 1)
PROD = Environment(2, "Production", "prod-key", 1)
STORAGE_WITH_EVENTS = [{"id": 1, "total_events_received": 5}]
STORAGE_EMPTY = [{"id": 2, "total_events_received": 0}]

SAFE_ENV = {
    "FLAGSMITH_FRONTEND_URL": "http://localhost:8000",
    "FLAGSMITH_DOMAIN": "localhost:8000",
    "DJANGO_SECRET_KEY": "a-long-random-value",
    "WAREHOUSE_CREDENTIALS_SECRET": "another-long-value",
    "DATABASE_URL": "postgresql://postgres:s3cret@postgres:5432/flagsmith",
    "TASK_RUN_METHOD": "TASK_PROCESSOR",
}


def box(role, state="running", env=None, published=None, exit_code=0, health="healthy", image=None):
    image = image or ("postgres:15.20-alpine" if role == "postgres" else "docker.flagsmith.com/flagsmith/flagsmith:2.295.2")
    return Container(role, role, state, health, exit_code, env or {}, published or [], image=image)


def healthy_containers(**api_env):
    return [
        box("api", env={**SAFE_ENV, **api_env}, published=[("127.0.0.1", "8000")]),
        box("task-processor", env=SAFE_ENV),
        box("migrate", state="exited", health=None),
        box("postgres", env={"POSTGRES_PASSWORD": "s3cret"}),
    ]


def ctx(containers=None, storage=None, envs=(DEV,), running=None, lookups=(0.01, 0.02, 0.01)) -> Context:
    c = Context(URL, admin=None, environments=list(envs), containers=containers)
    c._storage = storage if storage is not None else {e.api_key: STORAGE_WITH_EVENTS for e in envs}
    c._running = running if running is not None else {e.api_key: 1 for e in envs}
    c._lookups = list(lookups)
    return c


JIT = {"value": "off"}


LOGIN_PAGE = {"value": "http://localhost:8000/oauth/authorize/"}


@pytest.fixture(autouse=True)
def server_answers(monkeypatch):
    LOGIN_PAGE["value"] = "http://localhost:8000/oauth/authorize/"

    class Ok:
        status_code = 200

        def json(self):
            return {"authorization_endpoint": LOGIN_PAGE["value"]}

    monkeypatch.setattr(checks.requests, "get", lambda *a, **k: Ok())
    JIT["value"] = "off"
    monkeypatch.setattr(checks, "postgres_setting", lambda container, name: JIT["value"])


def test_all_healthy_is_ready():
    results = checks.run_checks(ctx(healthy_containers()))
    assert [r.status for r in results] == [GREEN] * 8
    assert verdict(results)[0] == "Ready."


def test_missing_frontend_url_is_red():
    containers = healthy_containers()
    del containers[0].env["FLAGSMITH_FRONTEND_URL"]
    r = checks.check_login_link(ctx(containers))
    assert r.status == RED and "localhost:8080" in r.line and r.fix == "login"


def test_login_metadata_pointing_elsewhere_is_red_even_without_docker():
    LOGIN_PAGE["value"] = "http://localhost:8080/oauth/authorize/"
    r = checks.check_login_link(ctx(containers=None))
    assert r.status == RED and "localhost:8080" in r.line
    assert any("oauth-authorization-server" in e for e in r.evidence)


def test_frontend_url_for_another_host_is_amber():
    r = checks.check_login_link(ctx(healthy_containers(FLAGSMITH_FRONTEND_URL="https://flags.example.com")))
    assert r.status == AMBER


def test_storage_off_where_an_experiment_runs():
    c = ctx(healthy_containers(), {"dev-key": STORAGE_WITH_EVENTS, "prod-key": []}, envs=(DEV, PROD))
    storage, ab = checks.check_storage(c), checks.check_ab_results(c)
    assert storage.status == RED and "Production" in storage.line
    assert ab.status == RED and ab.line.startswith("Fix experiment storage first")
    assert any("Production: 0 storage" in e for e in storage.evidence)


def test_storage_off_with_no_experiments_is_only_worth_a_look():
    c = ctx(healthy_containers(), {"dev-key": STORAGE_WITH_EVENTS, "prod-key": []}, envs=(DEV, PROD),
            running={"dev-key": 0, "prod-key": 0})
    assert checks.check_storage(c).status == AMBER
    ab = checks.check_ab_results(c)
    assert ab.status == GREEN and ab.shown_title == "No A/B tests running yet"


def test_running_experiment_with_no_results_points_to_the_cloud():
    r = checks.check_ab_results(ctx(healthy_containers(), {"dev-key": STORAGE_EMPTY}))
    assert r.status == RED and "cloud" in r.line and r.steps


def test_every_check_says_how_it_knows():
    for result in checks.run_checks(ctx(healthy_containers())):
        assert result.evidence, result.id


def test_default_secrets_are_named():
    containers = healthy_containers(DJANGO_SECRET_KEY="secret", DATABASE_URL="postgresql://postgres:password@db/x")
    r = checks.check_secrets(ctx(containers))
    assert r.status == AMBER
    assert "secret key" in r.line and "database password" in r.line and "experiment-storage" not in r.line


def test_ports_open_to_every_network():
    containers = healthy_containers()
    containers[0].published = [("0.0.0.0", "8000")]
    r = checks.check_network(ctx(containers))
    assert r.status == AMBER and "8000" in r.line and r.fix == "network"


def test_failed_database_setup_explains_the_stuck_server():
    containers = healthy_containers()
    containers[0].state = "created"
    containers[2].exit_code = 1
    r = checks.check_services(ctx(containers))
    assert r.status == RED
    assert "database setup step failed" in r.line and "isn't running (it's created)" in r.line


def test_stopped_helper_service():
    containers = healthy_containers()
    containers[1].state = "exited"
    r = checks.check_services(ctx(containers))
    assert r.status == RED and "helper service" in r.line


def test_without_docker_checks_say_so():
    c = ctx(containers=None)
    c.docker_problem = "Docker isn't installed on this computer."
    assert checks.check_login_link(c).status == GREEN  # the login metadata still answers
    LOGIN_PAGE["value"] = ""
    assert checks.check_login_link(c).status == UNKNOWN
    assert "couldn't look inside" in checks.check_network(c).line


def test_verdict_wording():
    r = checks.CheckResult("x", "t", "ok", RED, "")
    a = checks.CheckResult("y", "t", "ok", AMBER, "")
    assert verdict([r, a]) == ("Not yet.", "1 thing needs fixing first, and 1 is worth a look.")
    assert verdict([a])[0] == "Almost."


def test_default_secrets_turn_red_when_open_to_the_network():
    containers = healthy_containers(DJANGO_SECRET_KEY="secret")
    assert checks.check_secrets(ctx(containers)).status == AMBER
    containers[0].published = [("0.0.0.0", "8000")]
    r = checks.check_secrets(ctx(containers))
    assert r.status == RED and "anyone nearby" in r.line


def test_slow_lookups_with_jit_on_are_red_and_fixable():
    JIT["value"] = "on"
    r = checks.check_database_speed(ctx(healthy_containers(), lookups=(1.55, 1.59, 2.78)))
    assert r.status == RED and r.fix == "database"
    assert "1.6 s" in r.line and "slowest: 2.8 s" in r.line and "at 3 s" in r.line and "JIT setting" in r.line
    assert "hasn't cached" in r.line
    assert any("issues/9132" in e for e in r.evidence) and any("pull/9142" in e for e in r.evidence)
    assert any("1.55s, 1.59s, 2.78s" in e for e in r.evidence)


def test_slow_lookups_without_jit_are_amber_with_no_fix():
    # The cause isn't confirmed, so Doctor doesn't claim it: amber, not red.
    r = checks.check_database_speed(ctx(healthy_containers(), lookups=(1.5, 1.5, 1.5)))
    assert r.status == AMBER and r.fix is None and "JIT is off" in r.line


def test_slow_lookups_without_docker_are_amber():
    c = ctx(healthy_containers(), lookups=(1.5, 1.5, 1.5))
    c.containers = None
    r = checks.check_database_speed(c)
    assert r.status == AMBER and r.fix is None and "couldn't read the JIT setting" in r.line


def test_quick_lookups_are_green_even_with_jit_on():
    JIT["value"] = "on"
    r = checks.check_database_speed(ctx(healthy_containers(), lookups=(0.02, 0.05, 0.01)))
    assert r.status == GREEN and r.fix is None


def test_somewhat_slow_lookups_are_worth_a_look():
    JIT["value"] = "on"
    assert checks.check_database_speed(ctx(healthy_containers(), lookups=(0.4, 0.5, 0.4))).status == AMBER


def test_latest_image_and_old_postgres_are_worth_a_look():
    containers = healthy_containers()
    containers[0].image = "docker.flagsmith.com/flagsmith/flagsmith:latest"
    containers[3].image = "postgres:15.5-alpine"
    r = checks.check_versions(ctx(containers))
    assert r.status == AMBER and "latest" in r.line and "15.5" in r.line and "15.20" in r.line
    assert r.line.count(".") >= 2 and len(r.steps) == 3


def test_database_check_says_when_flagsmith_does_not_answer():
    c = ctx(healthy_containers())
    c._lookups = None
    def boom(url):
        raise checks.requests.ReadTimeout("slow")
    import pytest
    mp = pytest.MonkeyPatch()
    mp.setattr(checks, "time_uncached_lookups", boom)
    try:
        r = checks.check_database_speed(c)
    finally:
        mp.undo()
    assert r.status == UNKNOWN and r.id == "database" and r.fix is None and "didn't answer in time" in r.line


def test_a_failing_check_keeps_its_id():
    def broken(ctx):
        raise checks.DoctorAPIError("down")
    checks.CHECK_IDS[broken] = "storage"
    original = checks.CHECKS[:]
    checks.CHECKS[:] = [broken]
    try:
        assert checks.run_checks(ctx(healthy_containers()))[0].id == "storage"
    finally:
        checks.CHECKS[:] = original
        del checks.CHECK_IDS[broken]
