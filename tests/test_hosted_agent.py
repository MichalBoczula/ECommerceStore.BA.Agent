from collections.abc import Iterator

import pytest
from starlette.testclient import TestClient

from ecommerce_store_ba_agent.main import app


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    with TestClient(app) as client:
        yield client


def test_readiness_endpoint(client: TestClient) -> None:
    response = client.get("/readiness")

    assert response.status_code == 200


def test_responses_endpoint_returns_completed_message(client: TestClient) -> None:
    response = client.post("/responses", json={"input": "Smoke test", "store": False})

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["object"] == "response"
    assert result["status"] == "completed"
    (message,) = result["output"]
    assert message["type"] == "message"
    assert message["role"] == "assistant"
    (content,) = message["content"]
    assert content["type"] == "output_text"
    assert content["text"] == "BA agent runtime is ready."
