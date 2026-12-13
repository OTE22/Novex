"""Validated data-only interchange between discovery, extraction and publication."""
import re
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import PureWindowsPath
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return sha256(value if isinstance(value, bytes) else value.encode()).hexdigest()


def slug(text):
    name = re.sub(r"[^\w-]+", "-", text.casefold()).strip("-_")
    if name == "index" or PureWindowsPath(name).is_reserved():
        return "page-" + name
    return name[:60] or digest(text)[:16]


class SourceRejected(ValueError):
    """Signal a permanent source error using only a fixed, operator-safe explanation."""


class Record(BaseModel):
    """Disallow unknown fields and implicit coercion in stored and model-generated records."""
    model_config = ConfigDict(extra="forbid", strict=True)


class KnowledgeConfig(Record):
    """Bound one compilation batch and one traversal independently of interactive tool budgets."""
    threshold: int = Field(2, ge=1, le=100)
    workers: int = Field(4, ge=1, le=8)
    max_sources: int = Field(24, ge=1, le=100)
    max_bytes: int = Field(128000, ge=100, le=2000000)
    retries: int = Field(1, ge=0, le=3)
    timeout: int = Field(60, ge=1, le=300)
    pages: int = Field(5, ge=1, le=20)
    depth: int = Field(2, ge=0, le=5)
    tokens: int = Field(4000, ge=128, le=32000)
    seconds: float = Field(5, gt=0, le=30)
    network: bool = True


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100,
                                       pattern=r"^[^\x00-\x1f\[\]<>]+$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=800)]
PageId = Annotated[str, StringConstraints(pattern=r"^(sources|concepts|entities|repos|notes|questions)/[\w-]{1,90}$")]
Hash = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class Claim(Record):
    """Bind a paraphrase to a checked line and an exact quotation from normalized evidence."""
    text: Text
    line: int = Field(ge=1)
    quote: Text


class Extraction(Record):
    """Limit semantic output to a bounded, attributable receipt with no executable actions."""
    title: Name
    summary: Text
    concepts: list[Name] = Field(max_length=20)
    entities: list[Name] = Field(max_length=20)
    claims: list[Claim] = Field(min_length=1, max_length=15)
    relationships: list[Text] = Field(max_length=15)
    contradictions: list[Text] = Field(max_length=10)
    questions: list[Text] = Field(max_length=10)

    def check(self, text):
        lines = text.splitlines()
        if any(c.line > len(lines) or c.quote not in lines[c.line - 1] for c in self.claims):
            raise ValueError("Unsubstantiated citation.")
        return self


class Source(Record):
    """Keep original identity, version, provenance and the validated receipt together."""
    origin: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    kind: Literal["documents", "articles", "transcripts", "repositories"]
    revision: str
    checksum: Hash
    normalized: Hash
    acquired: str = Field(default_factory=timestamp)
    extraction: Extraction

    @property
    def key(self):
        return digest(self.origin)[:24]

    @property
    def page_id(self):
        return ("repos/" if self.kind == "repositories" else "sources/") + self.key


class Page(Record):
    """Validate Markdown frontmatter and enforce type-specific authority and lineage."""
    id: PageId
    type: Literal["sources", "concepts", "entities", "repos", "notes", "questions"]
    title: Name
    description: Text
    created: str = Field(default_factory=timestamp)
    updated: str = Field(default_factory=timestamp)
    revision: int = Field(1, ge=1)
    status: Literal["derived", "user-confirmed", "tool-verified", "hypothesis", "gap", "pointer", "resolved"]
    sources: list[PageId] = Field(default_factory=list)
    related: list[PageId] = Field(default_factory=list)
    aliases: list[Name] = Field(default_factory=list)
    evidence: Source | None = None
    body: str

    @model_validator(mode="after")
    def validate_kind(self):
        for stamp in (self.created, self.updated):
            if datetime.fromisoformat(stamp).tzinfo is None:
                raise ValueError("Timezone required.")
        if self.id.split("/")[0] != self.type:
            raise ValueError("Invalid page category.")
        if self.type in ("sources", "repos"):
            if not self.evidence or self.evidence.page_id != self.id or self.status != "derived":
                raise ValueError("Missing source provenance.")
        elif self.evidence:
            raise ValueError("Only original sources have evidence.")
        if self.type in ("concepts", "entities") and (not self.sources or self.status != "derived"):
            raise ValueError("Missing topic evidence.")
        if self.type == "questions" and self.status not in ("gap", "pointer", "resolved"):
            raise ValueError("Invalid question state.")
        if self.type == "notes" and self.status not in ("user-confirmed", "tool-verified", "hypothesis", "derived"):
            raise ValueError("Invalid finding state.")
        return self


class KnowledgeEvent(Record):
    """Correlate numeric operational measurements with a project and an originating turn."""
    workspace: str
    session: str
    job: str
    at: str = Field(default_factory=timestamp)
    kind: Literal["started", "discovered", "extracting", "extracted", "duplicate", "retry", "error",
                  "promoted", "updated", "indexed", "complete", "incomplete", "failed", "cancelled",
                  "retrieved", "gap", "consolidated", "queued", "recovered"]
    metrics: dict[str, int | float] = Field(default_factory=dict)
