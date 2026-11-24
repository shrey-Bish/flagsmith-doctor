"""How a self-test run is summed up: works, almost, or broken."""

from flagsmith_doctor.selftest import SelfTestResult, Step


def result(*steps):
    return SelfTestResult("Production", list(steps), switch_seconds=0.05, event_seconds=15)


def test_everything_arrives():
    r = result(Step("a", True), Step("b", True))
    assert (r.level, r.headline) == ("ok", "Round trip works.")
    assert "under 0.1 seconds" in r.summary and "doctor_selftest" in r.summary


def test_storage_off_with_no_experiment_is_almost_not_broken():
    r = result(Step("Flip it on", True), Step("It arrives on your server", False, "Results would be lost.", warn=True))
    assert (r.level, r.headline) == ("almost", "Almost.")
    assert r.summary == "Switches work. Results would be lost."


def test_a_real_failure_is_broken():
    r = result(Step("It arrives on your server", False, "Results are being lost right now."), Step("Tidy up", True))
    assert (r.level, r.headline) == ("broken", "Not yet.")
