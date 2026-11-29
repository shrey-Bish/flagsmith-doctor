"""A small client for the Flagsmith admin API.

Doctor talks to two Flagsmith APIs:

* the admin API (``/api/v1/...``), with an admin credential, to make, flip
  and delete the test switch and to read experiment storage;
* the SDK API, through the official Flagsmith Python SDK, to act like an app.

This module covers the admin side only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import requests

TIMEOUT_SECONDS = 10


class DoctorAPIError(Exception):
    """The admin API answered with an error, or could not be reached."""

    def __init__(self, message: str, status: int | None = None, body: Any = None):
        super().__init__(message)
        self.status = status
        self.body = body


@dataclass
class Environment:
    id: int
    name: str
    api_key: str
    project_id: int


class FlagsmithAdmin:
    """Calls the admin API of one Flagsmith server.

    Pass either an Organisation API key (``api_key``), or the email and
    password of a Flagsmith user, which are swapped for a login token.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        email: str | None = None,
        password: str | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_url = f"{self.base_url}/api/v1/"
        self.session = requests.Session()
        if api_key:
            self.session.headers["Authorization"] = f"Api-Key {api_key.strip()}"
        elif email and password:
            token = self._login(email, password)
            self.session.headers["Authorization"] = f"Token {token}"
        else:
            raise DoctorAPIError(
                "No admin login given. Set FLAGSMITH_API_KEY, or "
                "FLAGSMITH_EMAIL and FLAGSMITH_PASSWORD."
            )

    def _login(self, email: str, password: str) -> str:
        try:
            data = self.request("POST", "auth/login/", {"email": email, "password": password}, auth=False)
        except DoctorAPIError as e:
            if e.status in (400, 401, 403):
                raise DoctorAPIError("Flagsmith didn't accept that email and password.", e.status) from e
            raise
        if not isinstance(data, dict) or "key" not in data:
            raise DoctorAPIError(
                "Flagsmith accepted the login but sent no token back. "
                "If two-factor login is on, use FLAGSMITH_API_KEY instead."
            )
        return data["key"]

    def request(
        self, method: str, path: str, body: Any = None, auth: bool = True
    ) -> Any:
        url = self.api_url + path.lstrip("/")
        send = self.session.request if auth else requests.request
        try:
            response = send(method, url, json=body, timeout=TIMEOUT_SECONDS)
        except requests.RequestException as e:
            raise DoctorAPIError(
                f"Could not reach Flagsmith at {self.base_url}: {e}"
            ) from e
        try:
            data = response.json() if response.content else None
        except ValueError:
            data = response.text[:300]
        if response.status_code >= 400:
            raise DoctorAPIError(
                f"{method} {path} failed with {response.status_code}: {data}",
                status=response.status_code,
                body=data,
            )
        if response.content and "html" in response.headers.get("Content-Type", ""):
            # Flagsmith answers unknown /api/v1/ addresses with its dashboard
            # page and a success code (Flagsmith issue #9175). Don't read that
            # as a pass.
            raise DoctorAPIError(
                f"{method} {path} answered with the dashboard page instead of data, so this Flagsmith "
                "doesn't have that address. It may be an older version. (Flagsmith issue #9175)",
                status=404,
                body=None,
            )
        return data

    # --- lookups -----------------------------------------------------------

    def environments(self) -> list[Environment]:
        found = []
        for project in _results(self.request("GET", "projects/")):
            data = self.request("GET", f"environments/?project={project['id']}")
            for env in _results(data):
                found.append(
                    Environment(env["id"], env["name"], env["api_key"], project["id"])
                )
        return found

    def find_environment(self, wanted: str | None) -> Environment:
        """Find an environment by its key or name, or take the first one."""
        envs = self.environments()
        if not envs:
            raise DoctorAPIError("This Flagsmith has no environments yet.")
        if not wanted:
            return envs[0]
        for env in envs:
            if wanted in (env.api_key, env.name):
                return env
        names = ", ".join(f"{e.name} ({e.api_key})" for e in envs)
        raise DoctorAPIError(f"No environment called {wanted!r}. Found: {names}")

    # --- switches ----------------------------------------------------------

    def create_feature(self, project_id: int, name: str, description: str) -> dict:
        return self.request(
            "POST",
            f"projects/{project_id}/features/",
            {"name": name, "default_enabled": False, "description": description},
        )

    def delete_feature(self, project_id: int, feature_id: int) -> None:
        self.request("DELETE", f"projects/{project_id}/features/{feature_id}/")

    def set_enabled(self, env_key: str, feature_id: int, enabled: bool) -> None:
        """Turn a switch on or off in one environment.

        The v1 API needs the feature state's own id, so look it up first:
        the environment-wide state is the one with no identity and no segment.
        """
        data = self.request("GET", f"environments/{env_key}/featurestates/?feature={feature_id}")
        states = [
            s
            for s in _results(data)
            if s.get("feature") == feature_id
            and not s.get("identity")
            and not s.get("feature_segment")
        ]
        if not states:
            raise DoctorAPIError("Could not find the test switch in this environment.")
        self.request(
            "PATCH",
            f"environments/{env_key}/featurestates/{states[0]['id']}/",
            {"enabled": enabled},
        )

    # --- experiment storage ------------------------------------------------

    def running_experiments(self, env_key: str) -> int:
        data = self.request("GET", f"environments/{env_key}/experiments/")
        return int((data or {}).get("status_counts", {}).get("running", 0))

    def warehouse_connections(self, env_key: str) -> list[dict]:
        return _results(self.request("GET", f"environments/{env_key}/warehouse-connections/"))

    def stored_event_names(self, env_key: str, connection_id: int) -> tuple[list[str], bool]:
        """The A/B result names in one storage connection, and whether the list was cut short."""
        data = self.request("GET", f"environments/{env_key}/warehouse-connections/{connection_id}/events/") or {}
        return list(data.get("events") or []), bool(data.get("is_truncated"))


def _results(data: Any) -> list:
    """List endpoints return either a plain list or a page with ``results``."""
    if isinstance(data, dict):
        return data.get("results", [])
    return data or []
