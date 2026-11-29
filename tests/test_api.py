"""The admin API client never reads the dashboard page as a pass (Flagsmith issue #9175)."""

import pytest

from flagsmith_doctor.api import DoctorAPIError, FlagsmithAdmin


class Html:
    status_code = 200
    content = b"<!doctype html><html>dashboard</html>"
    headers = {"Content-Type": "text/html; charset=utf-8"}
    text = content.decode()

    def json(self):
        raise ValueError


def test_dashboard_page_with_200_is_an_error(monkeypatch):
    admin = FlagsmithAdmin.__new__(FlagsmithAdmin)
    admin.base_url, admin.api_url = "http://localhost:8000", "http://localhost:8000/api/v1/"
    admin.session = type("S", (), {"request": lambda self, *a, **k: Html()})()
    with pytest.raises(DoctorAPIError, match="#9175") as e:
        admin.request("GET", "environments/x/warehouse-connections/")
    assert e.value.status == 404
