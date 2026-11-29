"""The live self-test: a real round trip through Flagsmith.

1. Make a throwaway switch (off).
2. Flip it on, the way you would in Flagsmith.
3. A small test app, using the official Flagsmith SDK, notices the change.
4. The test app sends one pretend A/B result.
5. The result arrives in your own server's experiment storage.
6. Tidy up: the switch is deleted.

Each step reports in plain English, so the CLI and the report card can show
it as it happens.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field
from typing import Callable

import requests
from flagsmith import Flagsmith
from flagsmith.analytics import EventProcessorConfig
from flagsmith.exceptions import FlagsmithClientError

from .api import DoctorAPIError, Environment, FlagsmithAdmin

EVENT_PREFIX = "doctor_selftest_"  # each run sends a result with its own name
TEST_IDENTIFIER = "flagsmith-doctor"
SWITCH_WAIT_SECONDS = 15
EVENT_WAIT_SECONDS = 90


def leftover(name: str) -> str:
    return (
        f"The test result “{name}” stays in experiment storage. It isn't linked to any real "
        "experiment, and Flagsmith's API has no way to delete it."
    )

POLL_SECONDS = 0.1  # the test app asks the SDK API, which is not rate limited
STORAGE_POLL_SECONDS = 2  # the admin API is rate limited, so ask it slowly


@dataclass
class Step:
    title: str
    ok: bool | None = None  # None = not run
    detail: str = ""
    seconds: float | None = None  # time since the test started
    warn: bool = False  # failed, but nothing real is lost yet (amber, not red)
    evidence: list[str] = field(default_factory=list)  # "How Doctor knows"


@dataclass
class SelfTestResult:
    environment: str
    steps: list[Step] = field(default_factory=list)
    switch_seconds: float | None = None  # flip -> test app saw it
    event_seconds: float | None = None  # send -> arrived on server
    event_name: str = ""

    @property
    def ok(self) -> bool:
        return all(s.ok for s in self.steps)

    @property
    def level(self) -> str:
        """ok, almost (only warnings: nothing real lost yet) or broken."""
        failed = [s for s in self.steps if s.ok is False]
        if not failed:
            return "ok"
        return "almost" if all(s.warn for s in failed) else "broken"

    @property
    def headline(self) -> str:
        return {"ok": "Round trip works.", "almost": "Almost.", "broken": "Not yet."}[self.level]

    @property
    def summary(self) -> str:
        if self.level == "ok":
            return (
                "Everything made it there and back. The switch reached the test app "
                f"in {_secs(self.switch_seconds)}, and the test result reached "
                f"your own server in {_secs(self.event_seconds)}. {leftover(self.event_name)}"
            )
        failed = next(s for s in self.steps if s.ok is False)
        if self.level == "almost":
            return f"Switches work. {failed.detail}"
        return f"The round trip broke at “{failed.title}”. {failed.detail}"


def run_selftest(
    admin: FlagsmithAdmin,
    env: Environment,
    on_step: Callable[[Step], None] = lambda step: None,
) -> SelfTestResult:
    result = SelfTestResult(environment=env.name)
    start = time.monotonic()
    feature_id: int | None = None
    app: Flagsmith | None = None
    name = f"{EVENT_PREFIX}{secrets.token_hex(3)}"
    result.event_name = name  # the switch and the test result share one fresh name

    def step(title: str, ok: bool, detail: str, warn: bool = False, evidence: list[str] | None = None) -> Step:
        s = Step(title, ok, detail, round(time.monotonic() - start, 1), warn, evidence or [])
        result.steps.append(s)
        on_step(s)
        return s

    try:
        # 1. Make a test switch
        feature = admin.create_feature(
            env.project_id,
            name,
            "Temporary switch made by Flagsmith Doctor's self-test. Safe to delete.",
        )
        feature_id = feature["id"]
        app = _test_app(admin.base_url, env.api_key)
        if app.get_environment_flags().is_feature_enabled(name):
            step("Make a test switch", False, f"“{name}” started switched on, but it should start off.")
            return result
        step("Make a test switch", True, f"Called “{name}”. Your users never see it.")

        # 2. Flip it on
        admin.set_enabled(env.api_key, feature_id, True)
        flipped_at = time.monotonic()
        step("Flip it on", True, f"Switched on in {env.name}, just like you would in Flagsmith.")

        # 3. The test app hears about it
        seen = _wait_for(lambda: app.get_environment_flags().is_feature_enabled(name), SWITCH_WAIT_SECONDS)
        if not seen:
            step(
                "The test app hears about it",
                False,
                f"After {SWITCH_WAIT_SECONDS} seconds the test app still saw the switch as off. "
                "Your server may be caching flags for too long.",
            )
            return result
        result.switch_seconds = time.monotonic() - flipped_at
        step(
            "The test app hears about it",
            True,
            f"The test app, standing in for yours, saw the change in {_secs(result.switch_seconds)}.",
        )

        # 4. Send a test A/B result
        storage = admin.warehouse_connections(env.api_key)
        # Counters and timestamps can't prove that *this* result arrived (any
        # other result would move them too), so the result carries this run's
        # own name and Doctor looks for that exact name in storage.
        sent_at = time.monotonic()
        app.track_event(name, identifier=TEST_IDENTIFIER)
        app.flush_events()
        step("Send a test A/B result", True, "One pretend visitor, one pretend click, sent by the test app.")

        # 5. It arrives on your server
        if not storage:
            reply = _probe_events_api(admin.base_url, env.api_key, name)
            running = admin.running_experiments(env.api_key)
            evidence = [
                f"The events API answered: {reply}",
                f"{env.name}: no experiment storage, {running} running experiment(s)",
            ]
            if running:
                step(
                    "It arrives on your server",
                    False,
                    f"Experiment storage is off in {env.name}, so the result was thrown away without "
                    "telling the app. An A/B test is running here, so its results are being lost right now.",
                    evidence=evidence,
                )
            else:
                step(
                    "It arrives on your server",
                    False,
                    f"Results would be lost once you start an A/B test in {env.name}: experiment storage "
                    "is off there, so the test result was thrown away without telling the app.",
                    warn=True,
                    evidence=evidence,
                )
            return result
        cut_short = False

        def arrived() -> bool:
            nonlocal cut_short
            cut_short = False
            for conn in storage:
                names, truncated = admin.stored_event_names(env.api_key, conn["id"])
                if name in names:
                    return True
                cut_short = cut_short or truncated
            return False

        if not _wait_for(arrived, EVENT_WAIT_SECONDS, STORAGE_POLL_SECONDS):
            if cut_short:
                step(
                    "It arrives on your server",
                    False,
                    f"Doctor couldn't confirm it. Experiment storage holds so many result names that "
                    f"Flagsmith only lists some of them, and “{name}” wasn't among those listed.",
                    warn=True,
                    evidence=[f"{env.name}: the stored result list was cut short (is_truncated: true)"],
                )
            else:
                step(
                    "It arrives on your server",
                    False,
                    f"After {EVENT_WAIT_SECONDS} seconds “{name}” had not shown up in experiment storage. "
                    "Check that the background task processor is running.",
                )
            return result
        result.event_seconds = time.monotonic() - sent_at
        step(
            "It arrives on your server",
            True,
            f"“{name}” is in your server's experiment storage after {_secs(result.event_seconds)}, not in the cloud.",
            evidence=[f"Found by name in GET /api/v1/environments/{env.api_key}/warehouse-connections/<id>/events/"],
        )
    except (DoctorAPIError, FlagsmithClientError) as e:
        step("Self-test stopped", False, str(e))
    finally:
        if app is not None:
            app.close()
        if feature_id is not None:
            try:
                admin.delete_feature(env.project_id, feature_id)
                note = f" {leftover(name)}" if result.event_seconds is not None else ""
                step("Tidy up", True, f"The test switch is deleted.{note}")
            except DoctorAPIError as e:
                step("Tidy up", False, f"Could not delete “{name}”, please delete it by hand. {e}")
    return result


def _test_app(base_url: str, env_key: str) -> Flagsmith:
    """A stand-in for the user's app, sending A/B results to this server."""
    return Flagsmith(
        environment_key=env_key,
        api_url=f"{base_url}/api/v1/",
        enable_events=True,
        event_processor_config=EventProcessorConfig(events_api_url=f"{base_url}/api/"),
    )


def _secs(seconds: float | None) -> str:
    if seconds is None:
        return "an unknown time"
    return "under 0.1 seconds" if seconds < 0.1 else f"{seconds:.1f} seconds"


def _wait_for(check: Callable[[], bool], seconds: float, every: float = POLL_SECONDS) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(every)
    return False


def _probe_events_api(base_url: str, env_key: str, name: str) -> str:
    """Ask the events API directly, to show why the SDK's result was dropped."""
    try:
        r = requests.post(
            f"{base_url}/api/v1/events",
            json={"events": [{"event": name, "identifier": TEST_IDENTIFIER}]},
            headers={"X-Environment-Key": env_key},
            timeout=10,
        )
        return f"{r.status_code} {r.text[:160]}"
    except requests.RequestException as e:
        return f"no answer ({e})"
