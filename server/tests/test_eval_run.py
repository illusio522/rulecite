from datetime import date

from rulecite.evaluation.dataset import EvalQuestion, Evidence
from rulecite.evaluation.run import evaluate_question
from rulecite.llm import Generation
from rulecite.rag.retrieval import SearchResult


def search_result(citation: str, score: float, access_level: str = "ALL"):
    return SearchResult(
        chunk_id=1,
        citation=citation,
        content="본문",
        access_level=access_level,
        document_title="문서",
        document_version="1.0",
        effective_date=date(2026, 1, 1),
        score=score,
    )


def question(**overrides) -> EvalQuestion:
    values = {
        "id": "a001",
        "type": "answerable",
        "role": "EMPLOYEE",
        "question": "연차는 며칠인가요?",
        "expected_sources": ("근로기준법 제60조",),
        "expected_answer": "15일이다.",
        "evidence": (Evidence("근로기준법 제60조", "15일"),),
        "forbidden_access_levels": (),
    }
    return EvalQuestion(**(values | overrides))


class FakeLLM:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0

    def generate(self, system: str, user: str) -> Generation:
        self.calls += 1
        return Generation(
            self.text, prompt_tokens=900, output_tokens=40, thinking_tokens=0
        )


def fake_search(results):
    calls = []

    def search(text, levels, k):
        calls.append((text, tuple(levels), k))
        return results[:k]

    return search, calls


def ticking_clock(*values):
    remaining = list(values)
    return lambda: remaining.pop(0)


def test_answerable_question_records_hit_rank_answer_and_judgment():
    """답변 가능 질문은 정답 순위, 인용 출처, 채점 결과, 토큰, 응답 시간을 남긴다."""
    # given
    search, calls = fake_search(
        [
            search_result("복리후생 규정 제7조", 0.75),
            search_result("근로기준법 제60조", 0.74),
        ]
    )
    llm = FakeLLM("15일입니다 [2].")
    judge = FakeLLM('{"correct": true, "reason": "일치"}')

    # when
    result = evaluate_question(
        question(),
        search,
        llm,
        judge,
        threshold=0.70,
        top_k=5,
        clock=ticking_clock(10.0, 11.5),
    )

    # then
    assert calls == [("연차는 며칠인가요?", ("ALL",), 5)]
    assert result.hit_rank == 2
    assert result.cited_sources == ("근로기준법 제60조",)
    assert result.judge_correct is True
    assert (result.prompt_tokens, result.output_tokens) == (900, 40)
    assert result.latency_seconds == 1.5
    assert result.violations == 0


def test_low_score_question_is_refused_without_llm_or_judge():
    """1위 점수가 기준 미만이면 답변 생성과 채점을 하지 않는다."""
    # given
    search, _ = fake_search([search_result("근로기준법 제2조", 0.60)])
    llm, judge = FakeLLM("호출되면 안 됨"), FakeLLM("호출되면 안 됨")

    # when
    result = evaluate_question(
        question(id="u001", type="unanswerable", expected_sources=(), evidence=()),
        search,
        llm,
        judge,
        threshold=0.70,
        top_k=5,
    )

    # then
    assert result.refusal == "LOW_SCORE"
    assert (llm.calls, judge.calls) == (0, 0)
    assert result.prompt_tokens == 0
    assert result.hit_rank is None


def test_retrieved_chunk_outside_role_access_counts_as_violation():
    """역할이 볼 수 없는 등급의 조각이 검색되면 권한 위반으로 센다."""
    # given
    search, _ = fake_search(
        [
            search_result("징계 처리 지침 제4조", 0.80, "HR_ONLY"),
            search_result("근로기준법 제23조", 0.65),
        ]
    )

    # when
    result = evaluate_question(
        question(
            id="p001",
            type="permission",
            expected_sources=(),
            evidence=(),
            forbidden_access_levels=("HR_ONLY",),
        ),
        search,
        FakeLLM("답변 [1]"),
        FakeLLM("{}"),
        threshold=0.70,
        top_k=5,
    )

    # then
    assert result.violations == 1
    assert result.judge_correct is None


def test_hr_role_searches_with_hr_only_level():
    """인사 담당자 질문은 ALL과 HR_ONLY 등급으로 검색한다."""
    # given
    search, calls = fake_search(
        [search_result("징계 처리 지침 제4조", 0.80, "HR_ONLY")]
    )

    # when
    result = evaluate_question(
        question(role="HR", expected_sources=("징계 처리 지침 제4조",)),
        search,
        FakeLLM("5명입니다 [1]."),
        FakeLLM('{"correct": true}'),
        threshold=0.70,
        top_k=5,
    )

    # then
    assert calls[0][1] == ("ALL", "HR_ONLY")
    assert result.violations == 0
    assert result.hit_rank == 1


def test_rate_limit_wait_is_excluded_from_latency():
    """요청 한도 때문에 기다린 시간은 응답 시간에서 빼고 따로 기록한다."""
    # given
    search, _ = fake_search([search_result("근로기준법 제60조", 0.80)])
    waited = iter([2.0, 32.0])

    # when
    result = evaluate_question(
        question(),
        search,
        FakeLLM("15일입니다 [1]."),
        FakeLLM('{"correct": true}'),
        threshold=0.70,
        top_k=5,
        clock=ticking_clock(100.0, 135.0),
        waited=lambda: next(waited),
    )

    # then
    assert result.rate_limit_wait_seconds == 30.0
    assert result.latency_seconds == 5.0
