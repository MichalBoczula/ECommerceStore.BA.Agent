from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel


class EvidenceRecord(BaseModel):
    # Preserve LiveDocs fields that are useful to the model but are not used for runtime validation.
    model_config = ConfigDict(alias_generator=to_camel, extra="allow", strict=True)


class Operation(EvidenceRecord):
    type: Literal["api_contract"]
    method: str
    path: str


class Source(EvidenceRecord):
    id: Annotated[str, Field(min_length=1)]
    service: str
    snapshot_id: str


class EvidenceBundle(EvidenceRecord):
    schema_version: Literal[1] = 1
    service: str
    snapshot_id: str
    contract: Operation
    sources: Annotated[list[Source], Field(min_length=1)]

    @model_validator(mode="after")
    def validate_source_scope(self) -> Self:
        if any((source.service, source.snapshot_id) != (self.service, self.snapshot_id) for source in self.sources):
            raise ValueError("Every LiveDocs source must belong to the requested service and snapshot.")
        return self


class JiraRequirements(EvidenceRecord):
    source_id: Annotated[str, Field(min_length=1)]


class DraftRequest(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid", strict=True)

    knowledge_evidence: EvidenceBundle
    jira_requirements: JiraRequirements | None = None

    def source_ids(self) -> set[str]:
        ids = {source.id for source in self.knowledge_evidence.sources}
        if self.jira_requirements is not None:
            ids.add(self.jira_requirements.source_id)
        return ids
