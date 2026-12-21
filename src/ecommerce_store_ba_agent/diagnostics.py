"""Bounded diagnostics shared by the BA Responses protocol and span attributes."""

from dataclasses import dataclass

from opentelemetry.trace import Span
from pydantic import ValidationError

from .process import AcceptanceCriterion, Actor, DescriptionItem, ProcessDraft, Step, Transition, ValidationRule

# Pydantic locations can contain arbitrary model-generated keys. Only emit schema fields.
_FIELDS = {
    key: field.alias or name
    for model in (ProcessDraft, Actor, Step, Transition, AcceptanceCriterion, DescriptionItem, ValidationRule)
    for name, field in model.model_fields.items()
    for key in (name, field.alias or name)
}
_RULES = {
    "Process must have unique actor and step IDs and fit the diagram limits.": "diagram_limits",
    "Process must have one start, at least one end and an actor per step.": "start_end_actor",
    "Process, actor and step labels must be nonempty.": "blank_label",
    "Invalid transition endpoints.": "transition_endpoint",
    "Duplicate transition.": "duplicate_transition",
    "Every decision branch must have a condition.": "branch_condition",
    "A decision needs at least two branches.": "decision_branches",
    "Start and task steps need a single successor.": "successor_count",
    "Every step must be reachable from the start and lead to an end.": "unreachable_step",
    "A documented draft needs a description, validation rules, and an action type per step.": "documentation_fields",
    "Every validation rule must refer to a validation step.": "validation_step",
}
_KINDS = {
    "missing",
    "extra_forbidden",
    "json_invalid",
    "literal_error",
    "string_type",
    "string_too_short",
    "list_type",
    "model_type",
    "too_short",
    "too_long",
    "value_error",
    "schema_error",
    *_RULES.values(),
}


@dataclass(frozen=True)
class ValidationIssue:
    path: str
    kind: str
    count: int

    @classmethod
    def from_error(cls, exc: ValidationError) -> ValidationIssue:
        first = exc.errors(include_url=False, include_input=False, include_context=False)[0]
        kind = first["type"]
        if kind == "value_error":
            kind = _RULES.get(first["msg"].removeprefix("Value error, "), kind)
        # Discard the unknown key even if its spelling matches a different schema field.
        location = first["loc"][:-1] if kind == "extra_forbidden" else first["loc"]
        parts = [str(x) if isinstance(x, int) else _FIELDS.get(x, "unknown") for x in location]
        if kind == "extra_forbidden":
            parts.append("unknown")
        return cls(".".join(parts) or "root", kind if kind in _KINDS else "schema_error", exc.error_count())

    def record(self, span: Span) -> None:
        span.set_attribute("ba.validation.path", self.path)
        span.set_attribute("ba.validation.kind", self.kind)
        span.set_attribute("ba.validation.count", self.count)

    def metadata(self) -> dict[str, str]:
        return {
            "ba_validation_path": self.path,
            "ba_validation_kind": self.kind,
            "ba_validation_count": str(self.count),
        }
