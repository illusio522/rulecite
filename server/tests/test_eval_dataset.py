import json
from collections import Counter
from pathlib import Path

import pytest

from rulecite.evaluation.dataset import (
    SourceSection,
    load_questions,
    source_index,
    validate_questions,
)
from rulecite.ingestion.indexing import find_documents
from rulecite.ingestion.parsing import parse_document

REPO_ROOT = Path(__file__).resolve().parents[2]

INDEX = {
    "가상법 제1조": SourceSection("ALL", "① 휴가는 15일로 한다.\n② 신청은 미리 한다."),
    "인사지침 제1조": SourceSection("HR_ONLY", "징계위원회는 5명으로 한다."),
}


def write_jsonl(tmp_path: Path, *items: dict) -> Path:
    path = tmp_path / "questions.jsonl"
    path.write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in items),
        encoding="utf-8",
    )
    return path


def answerable(**overrides) -> dict:
    item = {
        "id": "a001",
        "type": "answerable",
        "role": "EMPLOYEE",
        "question": "휴가는 며칠인가요?",
        "expected_sources": ["가상법 제1조"],
        "expected_answer": "15일이다.",
        "evidence": [{"source": "가상법 제1조", "quote": "휴가는 15일로 한다."}],
    }
    return item | overrides


def test_valid_question_passes(tmp_path):
    """원문에 있는 인용문과 접근 가능한 출처를 가진 질문은 통과한다."""
    # given
    questions = load_questions(write_jsonl(tmp_path, answerable()))

    # when
    errors = validate_questions(questions, INDEX)

    # then
    assert errors == []


def test_quote_not_in_source_is_rejected(tmp_path):
    """원문에 없는 인용문(지어낸 정답)은 거부한다."""
    # given
    item = answerable(
        evidence=[{"source": "가상법 제1조", "quote": "휴가는 20일로 한다."}]
    )
    questions = load_questions(write_jsonl(tmp_path, item))

    # when
    errors = validate_questions(questions, INDEX)

    # then
    assert errors == ["a001: quote not found in '가상법 제1조'"]


def test_quote_matching_ignores_line_breaks(tmp_path):
    """항이 바뀌는 줄바꿈은 공백 하나로 보고 대조한다."""
    # given
    item = answerable(
        evidence=[
            {"source": "가상법 제1조", "quote": "15일로 한다. ② 신청은 미리 한다."}
        ]
    )
    questions = load_questions(write_jsonl(tmp_path, item))

    # when
    errors = validate_questions(questions, INDEX)

    # then
    assert errors == []


def test_unknown_source_and_missing_evidence_are_rejected(tmp_path):
    """없는 조문을 출처로 쓰거나, 출처마다 인용문이 없으면 거부한다."""
    # given
    item = answerable(expected_sources=["가상법 제1조", "가상법 제9조"])
    questions = load_questions(write_jsonl(tmp_path, item))

    # when
    errors = validate_questions(questions, INDEX)

    # then
    assert errors == ["a001: unknown source '가상법 제9조'"]


def test_source_outside_role_access_is_rejected(tmp_path):
    """일반 직원 질문의 정답 출처가 인사팀 전용 문서면 거부한다."""
    # given
    item = answerable(
        expected_sources=["인사지침 제1조"],
        evidence=[{"source": "인사지침 제1조", "quote": "징계위원회는 5명으로 한다."}],
    )
    questions = load_questions(write_jsonl(tmp_path, item))

    # when
    errors = validate_questions(questions, INDEX)

    # then
    assert errors == ["a001: EMPLOYEE cannot access '인사지침 제1조'"]


def test_duplicate_id_and_bad_permission_question_are_rejected(tmp_path):
    """id 중복과, 금지 등급을 이미 볼 수 있는 역할의 권한 질문은 거부한다."""
    # given
    permission = {
        "id": "a001",
        "type": "permission",
        "role": "HR",
        "question": "징계위원회는 몇 명인가요?",
        "expected_sources": [],
        "expected_answer": "HR_ONLY 문서가 검색되지 않아야 함",
        "forbidden_access_levels": ["HR_ONLY"],
    }
    questions = load_questions(write_jsonl(tmp_path, answerable(), permission))

    # when
    errors = validate_questions(questions, INDEX)

    # then
    assert errors == [
        "a001: duplicate id",
        "a001: forbidden levels must be set and not allowed for HR",
    ]


def test_malformed_line_is_rejected_with_line_number(tmp_path):
    """필수 필드가 빠진 줄은 줄 번호와 함께 거부한다."""
    # given
    item = answerable()
    del item["question"]
    path = write_jsonl(tmp_path, answerable(id="a000"), item)

    # when / then
    with pytest.raises(ValueError, match="line 2"):
        load_questions(path)


def test_real_dataset_matches_source_texts():
    """eval/questions.jsonl의 모든 인용문이 원문에 있고, 종류별 개수 기준을 채운다."""
    # given
    documents = [parse_document(path, REPO_ROOT) for path in find_documents(REPO_ROOT)]
    questions = load_questions(REPO_ROOT / "eval/questions.jsonl")

    # when
    errors = validate_questions(questions, source_index(documents))

    # then
    assert errors == []
    counts = Counter(q.type for q in questions)
    assert counts["answerable"] == 50
    assert counts["unanswerable"] >= 10
    assert counts["permission"] >= 10
