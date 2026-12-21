from asyncio import timeout
from dataclasses import dataclass
from importlib.resources import files
from json import dumps
from os import getenv
from typing import Literal

from azure.core.exceptions import AzureError
from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI, OpenAIError
from openai.types.responses import Response
from opentelemetry.trace import Span, StatusCode, get_tracer
from pydantic import ValidationError

from .contracts import DraftRequest
from .diagnostics import ValidationIssue
from .process import ProcessDraft

tracer = get_tracer(__name__)
MODEL_TIMEOUT_SECONDS = 105.0
type IncompleteReason = Literal["max_output_tokens", "content_filter"]


class DraftError(Exception):
    def __init__(
        self, code: str, *, issue: ValidationIssue | None = None, incomplete_reason: IncompleteReason | None = None
    ) -> None:
        self.code = code
        self.issue = issue
        self.incomplete_reason = incomplete_reason
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class DraftResult:
    draft: ProcessDraft
    model: str


def _mark_failed(span: Span, code: str) -> None:
    span.set_attribute("ba.error_code", code)
    span.set_status(StatusCode.ERROR)


class DraftWorkflow:
    def __init__(self, client: AsyncOpenAI, model: str, max_output_tokens: int) -> None:
        self._client = client
        self.model = model
        self._max_output_tokens = max_output_tokens
        prompt = files("ecommerce_store_ba_agent").joinpath("process-agent.md").read_text(encoding="utf-8").strip()
        schema = dumps(ProcessDraft.model_json_schema(by_alias=True), separators=(",", ":"), ensure_ascii=False)
        self._instructions = (
            f"{prompt}\n\nReturn exactly one JSON object matching this schema without Markdown.\n{schema}"
        )

    async def generate(self, payload: str, run_id: str | None) -> DraftResult:
        with tracer.start_as_current_span(
            "ba.generate_draft", record_exception=False, set_status_on_exception=False
        ) as span:
            if run_id is not None:
                span.set_attribute("ba.run_id", run_id)
            for attribute, env_var in (
                ("gen_ai.agent.name", "FOUNDRY_AGENT_NAME"),
                ("ba.agent_version", "FOUNDRY_AGENT_VERSION"),
            ):
                if value := getenv(env_var):
                    span.set_attribute(attribute, value)
            span.set_attribute("gen_ai.request.model", self.model)

            try:
                request = DraftRequest.model_validate_json(payload)
            except ValidationError:
                _mark_failed(span, "invalid_input")
                raise DraftError("invalid_input") from None
            try:
                response = await self._call_model(request)
                draft = self._validate_draft(response.output_text, request.source_ids())
            except DraftError as error:
                _mark_failed(span, error.code)
                if error.issue:
                    error.issue.record(span)
                raise

            span.set_attribute("ba.outcome", "draft_generated")
            span.set_status(StatusCode.OK)
            return DraftResult(draft=draft, model=response.model)

    async def _call_model(self, request: DraftRequest) -> Response:
        with tracer.start_as_current_span(
            "ba.model_call", record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attribute("gen_ai.request.model", self.model)
            span.set_attribute("ba.model_timeout_seconds", MODEL_TIMEOUT_SECONDS)
            try:
                async with timeout(MODEL_TIMEOUT_SECONDS):
                    response = await self._client.responses.create(
                        model=self.model,
                        instructions=self._instructions,
                        input=[{"type": "message", "role": "user", "content": request.model_dump_json(by_alias=True)}],
                        max_output_tokens=self._max_output_tokens,
                        store=False,
                    )
            except TimeoutError, APITimeoutError:
                _mark_failed(span, "model_timeout")
                raise DraftError("model_timeout") from None
            except APIStatusError as error:
                span.set_attribute("http.response.status_code", error.status_code)
                if error.request_id:
                    span.set_attribute("ba.provider_request_id", error.request_id)
                _mark_failed(span, "model_http_error")
                raise DraftError("model_http_error") from None
            except (AzureError, OpenAIError) as error:
                code = "model_connection_error" if isinstance(error, APIConnectionError) else "model_unavailable"
                _mark_failed(span, code)
                raise DraftError(code) from None

            span.set_attribute("gen_ai.response.id", response.id)
            span.set_attribute("gen_ai.response.model", response.model)
            span.set_attribute("ba.model_status", response.status or "unknown")
            if response._request_id:
                span.set_attribute("ba.provider_request_id", response._request_id)
            if response.usage is not None:
                span.set_attribute("gen_ai.usage.input_tokens", response.usage.input_tokens)
                span.set_attribute("gen_ai.usage.output_tokens", response.usage.output_tokens)

            if response.status == "incomplete":
                reason = response.incomplete_details.reason if response.incomplete_details else None
                _mark_failed(span, "model_incomplete")
                raise DraftError(
                    "model_incomplete",
                    incomplete_reason=reason if reason in ("max_output_tokens", "content_filter") else None,
                )
            if response.status != "completed":
                _mark_failed(span, "model_failed")
                raise DraftError("model_failed")
            if any(
                part.type == "refusal" for item in response.output if item.type == "message" for part in item.content
            ):
                _mark_failed(span, "model_refused")
                raise DraftError("model_refused")

            span.set_status(StatusCode.OK)
            return response

    @staticmethod
    def _validate_draft(text: str, source_ids: set[str]) -> ProcessDraft:
        with tracer.start_as_current_span(
            "ba.validate_draft", record_exception=False, set_status_on_exception=False
        ) as span:
            try:
                draft = ProcessDraft.model_validate_json(text)
            except ValidationError as exc:
                issue = ValidationIssue.from_error(exc)
            else:
                issue = ValidationIssue("description", "missing", 1) if draft.description is None else None
            if issue:
                issue.record(span)
                _mark_failed(span, "invalid_schema")
                raise DraftError("invalid_schema", issue=issue)
            try:
                draft.check_sources(source_ids)
            except ValueError:
                _mark_failed(span, "invalid_source_reference")
                raise DraftError("invalid_source_reference") from None

            span.set_attribute("ba.draft.step_count", len(draft.steps))
            span.set_attribute("ba.draft.acceptance_criterion_count", len(draft.acceptance_criteria))
            span.set_status(StatusCode.OK)
            return draft
