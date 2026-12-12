"""The unit of retrieval: one policy clause with its applicability metadata."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Clause:
    id: str
    title: str
    policy: str
    version: str
    body: str
    grades: list[str] = field(default_factory=list)       # grades the clause applies to (expanded, never empty)
    tiers: list[str] = field(default_factory=list)        # city tiers the clause applies to (expanded)
    claims: list[str] = field(default_factory=list)       # claim category, e.g. ["hotel"]
    supersedes: list[str] = field(default_factory=list)
    effective_from: str | None = None
    document_id: int | None = None
    document_title: str = ""
    depends_grade: bool = False                            # answer changes with the employee's grade
    depends_tier: bool = False                             # answer changes with the city tier

    @property
    def text(self) -> str:
        return f"{self.title}. {self.body}"

    @property
    def category(self) -> str:
        return self.claims[0] if self.claims else "general"

    def matches(self, grade: str | None, tier: str | None) -> bool:
        return (grade is None or grade in self.grades) and (tier is None or tier in self.tiers)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Clause":
        known = cls.__dataclass_fields__
        return cls(**{k: v for k, v in d.items() if k in known})
