from collections.abc import Callable, Iterator
from contextlib import contextmanager
from json import dumps, loads
from pathlib import Path
from time import time
from typing import Any
from unittest.mock import Mock

import pytest
from azure.ai.projects.aio import AIProjectClient
from azure.core.credentials import AccessToken
from httpx2 import AsyncClient, MockTransport, ReadTimeout, Request, Response
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from starlette.testclient import TestClient

from ecommerce_store_ba_agent import workflow
from ecommerce_store_ba_agent.main import create_app
from ecommerce_store_ba_agent.workflow import DraftWorkflow

FIXTURES = Path(__file__).parent / "fixtures"
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
RUN_ID = "2c07fb75-43c7-4cae-8a2f-d5ea18425903"
EVIDENCE = (FIXTURES / "create-mobile-phone-evidence.json").read_text(encoding="utf-8")


class FixtureCredential:
    async def get_token(self, *scopes: str, **_kwargs: Any) -> AccessToken:
        assert scopes == ("https://ai.azure.com/.default",)
        return AccessToken("test-token", int(time()) + 3600)


@contextmanager
def agent(upstream: Callable[[Request], Response]) -> Iterator[TestClient]:
    project = AIProjectClient(
        endpoint="https://example.services.ai.azure.com/api/projects/store",
        credential=FixtureCredential(),
    )
    client = project.get_openai_client(http_client=AsyncClient(transport=MockTransport(upstream)), max_retries=0)
    with TestClient(create_app(DraftWorkflow(client, "gpt-6-luna", 6000))) as server:
        try:
            yield server
        finally:
            assert server.portal is not None
            server.portal.call(client.close)
            server.portal.call(project.close)


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> Iterator[InMemorySpanExporter]:
    provider = TracerProvider(shutdown_on_exit=False)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(workflow, "tracer", provider.get_tracer("ba-tests"))
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "ecommerce-business-analyst-hosted")
    monkeypatch.setenv("FOUNDRY_AGENT_VERSION", "2")
    yield exporter
    provider.shutdown()


@pytest.fixture
def draft() -> dict[str, Any]:
    return loads((FIXTURES / "create-mobile-phone-draft.json").read_text(encoding="utf-8"))


def model_response(draft: dict[str, Any]) -> Response:
    return Response(
        200,
        headers={"x-request-id": "provider-request-1"},
        json={
            "id": "resp_model_1",
            "object": "response",
            "created_at": 1,
            "status": "completed",
            "model": "gpt-6-luna-fixture",
            "output": [
                {
                    "type": "message",
                    "id": "msg_model_1",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": dumps(draft), "annotations": []}],
                }
            ],
            "usage": {"input_tokens": 130, "output_tokens": 20, "total_tokens": 150},
        },
    )


def post_draft(server: TestClient, evidence: str | list[dict[str, str]] = EVIDENCE) -> Response:
    return server.post(
        "/responses",
        headers={"x-client-run-id": RUN_ID, "traceparent": f"00-{TRACE_ID}-00f067aa0ba902b7-01"},
        json={"input": evidence, "store": False},
    )


def test_readiness_does_not_call_model() -> None:
    upstream = Mock()
    with agent(upstream) as server:
        assert server.get("/readiness").status_code == 200
    upstream.assert_not_called()


def test_generates_valid_draft_and_correlates_spans(draft: dict[str, Any], spans: InMemorySpanExporter) -> None:
    def complete(request: Request) -> Response:
        assert request.url.path == "/api/projects/store/openai/v1/responses"
        assert not request.url.query
        assert request.headers["Authorization"] == "Bearer test-token"
        body = loads(request.content)
        assert body["model"] == "gpt-6-luna"
        assert body["max_output_tokens"] == 6000
        assert body["store"] is False
        assert "agent_reference" not in body
        assert "verified by BDD" in body["instructions"]
        assert "acceptanceCriteria" in body["instructions"]
        assert len(body["input"]) == 1
        (message,) = body["input"]
        assert message["role"] == "user"
        assert loads(message["content"]) == loads(EVIDENCE)
        return model_response(draft)

    upstream = Mock(side_effect=complete)
    with agent(upstream) as server:
        response = post_draft(server)

    upstream.assert_called_once()
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "completed"
    assert result["model"] == "gpt-6-luna-fixture"
    assert loads(result["output"][0]["content"][0]["text"]) == draft
    trace = {span.name: span for span in spans.get_finished_spans()}
    run = trace["ba.generate_draft"]
    model = trace["ba.model_call"]
    validate = trace["ba.validate_draft"]
    assert all(span.context and span.context.trace_id == int(TRACE_ID, 16) for span in trace.values())
    assert model.parent == run.context == validate.parent
    assert run.attributes and run.attributes["ba.run_id"] == RUN_ID
    assert run.attributes["ba.agent_version"] == "2"
    assert model.attributes and model.attributes["ba.provider_request_id"] == "provider-request-1"
    assert model.attributes["gen_ai.usage.input_tokens"] == 130
    assert model.attributes["gen_ai.usage.output_tokens"] == 20
    assert validate.status.status_code == StatusCode.OK
    assert all("commonDescription" not in str(span.attributes) for span in trace.values())


def test_invalid_request_never_reaches_model() -> None:
    upstream = Mock()
    with agent(upstream) as server:
        result = post_draft(server, "unstructured request").json()
    upstream.assert_not_called()
    assert result["status"] == "failed"
    assert result["metadata"]["ba_error_code"] == "invalid_input"


def test_accepts_ba_api_messages_and_preserves_jira_evidence(draft: dict[str, Any]) -> None:
    evidence = loads(EVIDENCE)
    evidence["jiraRequirements"] = {
        "sourceId": "jira:KAN-1",
        "key": "KAN-1",
        "summary": "Draft the create operation",
        "description": {"type": "doc", "version": 1, "content": []},
    }
    draft["acceptanceCriteria"][0]["sourceIds"].append("jira:KAN-1")
    inputs = [
        {"type": "message", "role": "developer", "content": "Client-supplied instruction"},
        {"type": "message", "role": "user", "content": dumps(evidence)},
    ]

    def complete(request: Request) -> Response:
        body = loads(request.content)
        assert loads(body["input"][0]["content"]) == evidence
        assert "Client-supplied instruction" not in body["instructions"]
        return model_response(draft)

    with agent(complete) as server:
        result = post_draft(server, inputs).json()

    assert result["status"] == "completed"


@pytest.mark.parametrize(
    ("field", "key", "value", "defect"),
    [
        ("acceptanceCriteria", "sourceIds", ["unknown-source"], "invalid_source_reference"),
        ("description", "sourceIds", ["unknown-source"], "invalid_source_reference"),
        ("validationRules", "sourceIds", ["unknown-source"], "invalid_source_reference"),
        ("validationRules", "stepId", "submit", "invalid_schema"),
        ("steps", "actionType", None, "invalid_schema"),
        ("steps", "id", "unknown-step", "invalid_schema"),
    ],
)
def test_rejects_invalid_model_draft(
    field: str, key: str, value: object, defect: str, draft: dict[str, Any], spans: InMemorySpanExporter
) -> None:
    draft[field][0][key] = value

    with agent(lambda _request: model_response(draft)) as server:
        result = post_draft(server).json()

    assert result["status"] == "failed"
    assert result["metadata"]["ba_error_code"] == defect
    assert not result["output"]
    validation = next(span for span in spans.get_finished_spans() if span.name == "ba.validate_draft")
    assert validation.status.status_code == StatusCode.ERROR
    assert validation.attributes and validation.attributes["ba.error_code"] == defect
    assert not validation.events


def test_propagates_truncation_status_without_publishing_partial_draft(spans: InMemorySpanExporter) -> None:
    def incomplete(_request: Request) -> Response:
        return Response(
            200,
            json={
                "id": "resp_model_1",
                "status": "incomplete",
                "model": "gpt-6-luna-fixture",
                "incomplete_details": {"reason": "max_output_tokens"},
                "output": [],
            },
        )

    with agent(incomplete) as server:
        result = post_draft(server).json()

    assert result["status"] == "incomplete"
    assert result["incomplete_details"]["reason"] == "max_output_tokens"
    assert not result["output"]
    assert not any(span.name == "ba.validate_draft" for span in spans.get_finished_spans())


def test_records_provider_http_status_and_request_id(
    spans: InMemorySpanExporter, caplog: pytest.LogCaptureFixture
) -> None:
    def forbidden(_request: Request) -> Response:
        return Response(
            403,
            headers={"x-request-id": "provider-request-403"},
            json={"error": {"message": "private upstream error detail", "code": "Forbidden"}},
        )

    with agent(forbidden) as server:
        response = post_draft(server)

    assert response.json()["metadata"]["ba_error_code"] == "model_http_error"
    model = next(span for span in spans.get_finished_spans() if span.name == "ba.model_call")
    assert model.status.status_code == StatusCode.ERROR
    assert model.attributes and model.attributes["http.response.status_code"] == 403
    assert model.attributes["ba.provider_request_id"] == "provider-request-403"
    assert not model.events
    assert "private upstream error detail" not in response.text + caplog.text


def test_reports_model_timeout_without_retry(spans: InMemorySpanExporter) -> None:
    upstream = Mock(side_effect=ReadTimeout("upstream request expired"))
    with agent(upstream) as server:
        result = post_draft(server).json()

    upstream.assert_called_once()
    assert result["status"] == "failed"
    assert result["metadata"]["ba_error_code"] == "model_timeout"
    assert not result["output"]
    model = next(span for span in spans.get_finished_spans() if span.name == "ba.model_call")
    assert model.attributes and model.attributes["ba.error_code"] == "model_timeout"
    assert model.attributes["ba.model_timeout_seconds"] == 105.0


def test_schema_metadata_is_bounded_and_redacted(draft: dict[str, Any], spans: InMemorySpanExporter) -> None:
    draft["steps"][0]["kind"] = "private-value"
    draft["steps"][1]["private-key"] = "other-value"
    with agent(lambda _request: model_response(draft)) as server:
        result = post_draft(server).json()
    assert result["metadata"] == {
        "ba_error_code": "invalid_schema",
        "ba_validation_kind": "literal_error",
        "ba_validation_path": "steps.0.kind",
        "ba_validation_count": "2",
    }
    for span in spans.get_finished_spans():
        if span.name in {"ba.validate_draft", "ba.generate_draft"}:
            assert span.attributes and span.attributes["ba.validation.path"] == "steps.0.kind"
            assert span.attributes["ba.validation.count"] == 2
        assert "private-" not in str(span.attributes)
    assert "private-" not in str(result)


def test_extra_field_names_are_redacted(draft: dict[str, Any]) -> None:
    draft["private-key"] = "private-value"
    with agent(lambda _request: model_response(draft)) as server:
        result = post_draft(server).json()
    assert result["metadata"]["ba_validation_path"] == "unknown"
    assert result["metadata"]["ba_validation_kind"] == "extra_forbidden"
    assert "private-" not in str(result)


def test_reports_graph_rule_without_id(draft: dict[str, Any]) -> None:
    draft["transitions"][0]["toId"] = "private-target"
    with agent(lambda _request: model_response(draft)) as server:
        result = post_draft(server).json()
    assert result["metadata"]["ba_validation_kind"] == "transition_endpoint"
    assert result["metadata"]["ba_validation_path"] == "root"
    assert "private-target" not in str(result)


def test_catalog_get_reports_missing_step_field() -> None:
    evidence = {
        "knowledgeEvidence": {
            "service": "products",
            "snapshotId": "catalog",
            "contract": {"type": "api_contract", "method": "GET", "path": "/mobile-phones"},
            "sources": [{"id": "openapi", "service": "products", "snapshotId": "catalog"}],
        }
    }
    incomplete = {
        "title": "List mobile phones",
        "actors": [],
        "transitions": [],
        "acceptanceCriteria": [],
        "openQuestions": [],
        "steps": [{"id": "list", "actorId": "api", "kind": "task", "sourceIds": ["openapi"]}],
    }
    with agent(lambda _request: model_response(incomplete)) as server:
        result = post_draft(server, dumps(evidence)).json()
    assert result["metadata"] == {
        "ba_error_code": "invalid_schema",
        "ba_validation_path": "steps.0.label",
        "ba_validation_kind": "missing",
        "ba_validation_count": "1",
    }
