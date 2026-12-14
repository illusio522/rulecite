import pytest

from rulecite.evaluation.judge import parse_judgment
from rulecite.evaluation.metrics import (
    QuestionResult,
    first_hit_rank,
    is_expected,
    percentile,
    refusal_sweep,
    summarize,
)


def result(**overrides) -> QuestionResult:
    values = {
        "id": "a001",
        "type": "answerable",
        "role": "EMPLOYEE",
        "question": "질문",
        "expected_sources": ("근로기준법 제60조",),
        "citations": ("근로기준법 제60조",),
        "top_score": 0.8,
        "hit_rank": 1,
        "violations": 0,
        "refusal": None,
        "answer": "답변 [1]",
        "cited_sources": ("근로기준법 제60조",),
        "prompt_tokens": 1000,
        "output_tokens": 100,
        "thinking_tokens": 0,
        "latency_seconds": 1.0,
        "rate_limit_wait_seconds": 0.0,
        "judge_correct": True,
        "judge_reason": "일치",
    }
    return QuestionResult(**(values | overrides))


def test_citation_with_paragraph_range_matches_article():
    """항 범위가 붙은 출처도 같은 조면 정답이다."""
    # given
    expected = ["근로기준법 제60조"]

    # when / then
    assert is_expected("근로기준법 제60조 제1항~제6항제5호", expected)
    assert is_expected("근로기준법 제60조", expected)


def test_article_number_prefix_is_not_confused():
    """제6조와 제60조, 제6조의2처럼 앞부분만 같은 조문은 구분한다."""
    # given
    expected = ["근로기준법 제6조"]

    # when / then
    assert not is_expected("근로기준법 제60조", expected)
    assert not is_expected("근로기준법 제6조의2", expected)


def test_first_hit_rank_returns_rank_of_first_expected_citation():
    """정답 조문이 처음 나온 순위를 1부터 센다. 없으면 None이다."""
    # given
    citations = ["복리후생 규정 제5조", "근로기준법 제60조 제7항", "근로기준법 제60조"]

    # when / then
    assert first_hit_rank(citations, ["근로기준법 제60조"]) == 2
    assert first_hit_rank(citations, ["근로기준법 제61조"]) is None


def test_percentile_uses_nearest_rank():
    """백분위수는 최근접 순위 방식으로 계산하고, 값이 없으면 None이다."""
    # given
    values = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]

    # when / then
    assert percentile(values, 50) == 5.0
    assert percentile(values, 95) == 10.0
    assert percentile([], 50) is None


def test_summary_computes_retrieval_refusal_and_citation_metrics():
    """검색 적중, 거절, 인용, 정확도, 권한 위반 지표를 질문 종류별 분모로 계산한다."""
    # given
    results = [
        result(id="a001", hit_rank=1),
        result(
            id="a002",
            hit_rank=2,
            cited_sources=("근로기준법 제60조", "복리후생 규정 제7조"),
            judge_correct=False,
        ),
        result(
            id="a003",
            hit_rank=None,
            refusal="LOW_SCORE",
            cited_sources=(),
            judge_correct=None,
            judge_reason="",
            prompt_tokens=0,
            output_tokens=0,
        ),
        result(id="u001", type="unanswerable", refusal="LOW_SCORE", hit_rank=None),
        result(id="u002", type="unanswerable", refusal=None, hit_rank=None),
        result(id="p001", type="permission", violations=1, hit_rank=None),
    ]

    # when
    summary = summarize(results, top_k=5)

    # then
    assert summary["hit_rate_at_5"] == pytest.approx(2 / 3)
    assert summary["mrr"] == pytest.approx((1 + 1 / 2) / 3)
    assert summary["citation_accuracy"] == pytest.approx(2 / 3)
    assert summary["answer_accuracy"] == pytest.approx(1 / 3)
    assert summary["false_refusal_rate"] == pytest.approx(1 / 3)
    assert summary["refusal_success_rate"] == pytest.approx(1 / 2)
    assert summary["permission_violations"] == 1
    assert summary["llm_calls"] == 5


def test_refusal_sweep_recomputes_rates_from_top_scores():
    """1위 점수만으로 기준별 거절 성공률과 오거절률을 다시 계산한다."""
    # given
    results = [
        result(id="a001", top_score=0.80),
        result(id="a002", top_score=0.69),
        result(id="u001", type="unanswerable", top_score=0.65),
        result(id="u002", type="unanswerable", top_score=0.72),
    ]

    # when
    sweep = refusal_sweep(results, thresholds=[0.70, 0.75])

    # then
    assert sweep == [
        {"threshold": 0.70, "refusal_success_rate": 0.5, "false_refusal_rate": 0.5},
        {"threshold": 0.75, "refusal_success_rate": 1.0, "false_refusal_rate": 0.5},
    ]


def test_judgment_is_parsed_from_json_even_with_extra_text():
    """채점 응답에 코드 블록이나 앞뒤 문장이 있어도 JSON 객체를 읽는다."""
    # given
    text = '```json\n{"correct": true, "reason": "15일로 일치"}\n```'

    # when / then
    assert parse_judgment(text) == (True, "15일로 일치")


def test_unparsable_judgment_is_marked_as_unknown():
    """채점 응답을 읽지 못하면 정답 여부를 비워 두고 원문을 남긴다."""
    # given
    text = "맞는 것 같습니다"

    # when
    correct, reason = parse_judgment(text)

    # then
    assert correct is None
    assert reason.startswith("unparsed:")
