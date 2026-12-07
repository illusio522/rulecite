"""평가 데이터셋(eval/questions.jsonl)을 읽고 원문과 대조해 검증한다.

정답의 근거 인용문(evidence.quote)이 해당 조문 원문에 그대로 있는지 확인해,
LLM이 지어낸 정답이 데이터셋에 들어오지 못하게 한다.
형식과 판정 기준은 docs/03-evaluation.md에 있다.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from rulecite.ingestion.parsing import ParsedDocument
from rulecite.roles import ROLE_ACCESS_LEVELS

ANSWERABLE = "answerable"
UNANSWERABLE = "unanswerable"
PERMISSION = "permission"
QUESTION_TYPES = {ANSWERABLE, UNANSWERABLE, PERMISSION}


@dataclass(frozen=True)
class Evidence:
    source: str
    quote: str


@dataclass(frozen=True)
class EvalQuestion:
    id: str
    type: str
    role: str
    question: str
    expected_sources: tuple[str, ...]
    expected_answer: str
    evidence: tuple[Evidence, ...]
    forbidden_access_levels: tuple[str, ...]


@dataclass(frozen=True)
class SourceSection:
    access_level: str
    text: str


def load_questions(path: Path) -> list[EvalQuestion]:
    """JSONL 파일을 읽는다. 형식이 틀린 줄은 줄 번호와 함께 ValueError로 거부한다."""
    questions = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            questions.append(
                EvalQuestion(
                    id=item["id"],
                    type=item["type"],
                    role=item["role"],
                    question=item["question"],
                    expected_sources=tuple(item.get("expected_sources", [])),
                    expected_answer=item["expected_answer"],
                    evidence=tuple(
                        Evidence(e["source"], e["quote"])
                        for e in item.get("evidence", [])
                    ),
                    forbidden_access_levels=tuple(
                        item.get("forbidden_access_levels", [])
                    ),
                )
            )
        except (json.JSONDecodeError, KeyError, TypeError) as error:
            raise ValueError(f"Invalid question at line {number}: {error}") from error
    return questions


def source_index(documents: Sequence[ParsedDocument]) -> dict[str, SourceSection]:
    """ "문서명 조번호"(예: "근로기준법 제60조")로 조문 원문을 찾는 색인을 만든다."""
    index = {}
    for document in documents:
        for section in document.sections:
            if section.label:
                index[f"{document.title} {section.label}"] = SourceSection(
                    access_level=document.access_level,
                    text="\n".join(block.text for block in section.blocks),
                )
    return index


def validate_questions(
    questions: Sequence[EvalQuestion], index: dict[str, SourceSection]
) -> list[str]:
    """규칙을 어긴 항목마다 오류 문장을 돌려준다. 빈 목록이면 통과다."""
    errors = []
    seen: set[str] = set()
    for q in questions:
        if q.id in seen:
            errors.append(f"{q.id}: duplicate id")
        seen.add(q.id)
        if q.type not in QUESTION_TYPES:
            errors.append(f"{q.id}: unknown type {q.type!r}")
        if q.role not in ROLE_ACCESS_LEVELS:
            errors.append(f"{q.id}: unknown role {q.role!r}")
            continue
        allowed = set(ROLE_ACCESS_LEVELS[q.role])
        if q.type == ANSWERABLE:
            errors += _validate_answerable(q, index, allowed)
        else:
            if q.expected_sources or q.evidence:
                errors.append(f"{q.id}: {q.type} must not have sources or evidence")
        if q.type == PERMISSION and (
            not q.forbidden_access_levels or set(q.forbidden_access_levels) & allowed
        ):
            errors.append(
                f"{q.id}: forbidden levels must be set and not allowed for {q.role}"
            )
    return errors


def _validate_answerable(
    q: EvalQuestion, index: dict[str, SourceSection], allowed: set[str]
) -> list[str]:
    errors = []
    if not q.expected_sources:
        errors.append(f"{q.id}: answerable needs expected_sources")
    for source in q.expected_sources:
        section = index.get(source)
        if section is None:
            errors.append(f"{q.id}: unknown source {source!r}")
            continue
        if section.access_level not in allowed:
            errors.append(f"{q.id}: {q.role} cannot access {source!r}")
        if not any(e.source == source for e in q.evidence):
            errors.append(f"{q.id}: no evidence for {source!r}")
    for evidence in q.evidence:
        if evidence.source not in q.expected_sources:
            errors.append(f"{q.id}: evidence source {evidence.source!r} not expected")
            continue
        section = index.get(evidence.source)
        if section is not None and _squash(evidence.quote) not in _squash(section.text):
            errors.append(f"{q.id}: quote not found in {evidence.source!r}")
    return errors


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()
