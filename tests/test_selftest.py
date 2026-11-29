"""How a self-test run is summed up: works, almost, or broken."""

import pytest

from flagsmith_doctor import selftest
from flagsmith_doctor.api import Environment
from flagsmith_doctor.selftest import SelfTestResult, Step, run_selftest


def result(*steps):
    return SelfTestResult("Production", list(steps), switch_seconds=0.05, event_seconds=15, event_name="doctor_selftest_abc123")


def test_everything_arrives():
    r = result(Step("a", True), Step("b", True))
    assert (r.level, r.headline) == ("ok", "Round trip works.")
    assert "under 0.1 seconds" in r.summary and "doctor_selftest_abc123" in r.summary


def test_storage_off_with_no_experiment_is_almost_not_broken():
    r = result(Step("Flip it on", True), Step("It arrives on your server", False, "Results would be lost.", warn=True))
    assert (r.level, r.headline) == ("almost", "Almost.")
    assert r.summary == "Switches work. Results would be lost."


def test_a_real_failure_is_broken():
    r = result(Step("It arrives on your server", False, "Results are being lost right now."), Step("Tidy up", True))
    assert (r.level, r.headline) == ("broken", "Not yet.")


class FakeAdmin:
    """A Flagsmith whose experiment storage holds whatever names a test says."""

    base_url = "http://localhost:8000"

    def __init__(self, stored=(), truncated=False, storage=True):
        self.stored, self.truncated, self.storage = list(stored), truncated, storage
        self.enabled = False

    def create_feature(self, project_id, name, description):
        self.name = name
        return {"id": 1}

    def set_enabled(self, env_key, feature_id, enabled):
        self.enabled = enabled

    def delete_feature(self, project_id, feature_id):
        pass

    def warehouse_connections(self, env_key):
        return [{"id": 7, "total_events_received": 999}] if self.storage else []

    def running_experiments(self, env_key):
        return 0

    def stored_event_names(self, env_key, connection_id):
        return self.stored, self.truncated


class FakeApp:
    def __init__(self, admin, arrives):
        self.admin, self.arrives = admin, arrives

    def get_environment_flags(self):
        admin = self.admin
        return type("Flags", (), {"is_feature_enabled": lambda _, name: admin.enabled})()

    def track_event(self, name, identifier):
        if self.arrives:
            self.admin.stored.append(name)

    def flush_events(self):
        pass

    def close(self):
        pass


def run(monkeypatch, admin, arrives):
    monkeypatch.setattr(selftest, "_test_app", lambda base, key: FakeApp(admin, arrives))
    monkeypatch.setattr(selftest, "EVENT_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(selftest, "STORAGE_POLL_SECONDS", 0.05)
    return run_selftest(admin, Environment(2, "Production", "prod-key", 1))


def test_only_this_runs_own_result_counts(monkeypatch):
    # Other results keep arriving (the counter moves), but not this run's one:
    # the old timestamp check would have passed here.
    admin = FakeAdmin(stored=["signup_click", "doctor_selftest_000000"])
    r = run(monkeypatch, admin, arrives=False)
    assert r.level == "broken" and "had not shown up" in r.summary


def test_result_found_by_its_own_name(monkeypatch):
    admin = FakeAdmin(stored=["signup_click"])
    r = run(monkeypatch, admin, arrives=True)
    assert r.level == "ok" and r.event_name == admin.name and r.event_name.startswith("doctor_selftest_")
    assert admin.name in r.summary


def test_cut_short_list_says_it_could_not_confirm(monkeypatch):
    admin = FakeAdmin(stored=["signup_click"], truncated=True)
    r = run(monkeypatch, admin, arrives=False)
    assert r.level == "almost" and "couldn't confirm" in r.summary


def test_leftover_note_only_when_the_result_arrived(monkeypatch):
    monkeypatch.setattr(selftest, "_probe_events_api", lambda *a: "404")
    r = run(monkeypatch, FakeAdmin(storage=False), arrives=False)
    assert "stays in experiment storage" not in " ".join(s.detail for s in r.steps)
