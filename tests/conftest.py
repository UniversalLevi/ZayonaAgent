import pytest
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _local_host_for_test_clients(monkeypatch):
    """The backend only answers local Host headers; Starlette's default test host is 'testserver'."""
    original = TestClient.__init__

    def init(self, app, base_url="http://127.0.0.1", *args, **kwargs):
        original(self, app, base_url=base_url, *args, **kwargs)

    monkeypatch.setattr(TestClient, "__init__", init)
