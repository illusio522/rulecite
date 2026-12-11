"""질문별 평가 결과(QuestionResult)를 docs/03-evaluation.md의 지표로 요약한다."""

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from rulecite.evaluation.dataset import ANSWERABLE, PERMISSION, UNANSWERABLE

# 답변 생성 모델 gemini-3.6-flash의 유료 가격(100만 토큰당 USD, 2026-11-05 확인).
# 생각 토큰은 출력 요금이 붙는다. 근거는 docs/adr/0002-llm-and-embedding-models.md.
PRICE_DATE = "2026-11-05"
INPUT_USD_PER_MILLION = 0.75
OUTPUT_USD_PER_MILLION = 3.75

DEFAULT_SWEEP = (0.60, 0.62, 0.64, 0.66, 0.68, 0.70, 0.72, 0.74, 0.76, 0.78, 0.80)


@dataclass(frozen=True)
class QuestionResult:
    id: str
    type: str
    role: str
    question: str
    expected_sources: tuple[str, ...]
    citations: tuple[str, ...]
    top_score: float | None
    hit_rank: int | None
    violations: int
    refusal: str | None
    answer: str
    cited_sources: tuple[str, ...]
    prompt_tokens: int
    output_tokens: int
    thinking_tokens: int
    # 무료 등급 요청 한도 대기 시간을 뺀 응답 시간
    latency_seconds: float
    rate_limit_wait_seconds: float
    judge_correct: bool | None
    judge_reason: str


def is_expected(citation: str, expected_sources: Sequence[str]) -> bool:
    """조각 출처가 정답 조문이면 True다. 항 범위가 붙어 있어도 조가 같으면 정답이다.

    "근로기준법 제6조"는 "근로기준법 제60조"와 구분한다.
    """
    return any(
        citation == source or citation.startswith(source + " ")
        for source in expected_sources
    )


def first_hit_rank(
    citations: Sequence[str], expected_sources: Sequence[str]
) -> int | None:
    for rank, citation in enumerate(citations, start=1):
        if is_expected(citation, expected_sources):
            return rank
    return None


def percentile(values: Sequence[float], p: float) -> float | None:
    """최근접 순위 방식의 백분위수. 값이 없으면 None이다."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(p / 100 * len(ordered)) - 1, 0)]


def estimated_cost_usd(result: QuestionResult) -> float:
    output = result.output_tokens + result.thinking_tokens
    return (
        result.prompt_tokens * INPUT_USD_PER_MILLION + output * OUTPUT_USD_PER_MILLION
    ) / 1_000_000


def summarize(results: Sequence[QuestionResult], top_k: int) -> dict:
    """질문별 결과를 지표로 요약한다. 분모가 0인 지표는 None이다."""
    answerable = [r for r in results if r.type == ANSWERABLE]
    unanswerable = [r for r in results if r.type == UNANSWERABLE]
    answered = [r for r in answerable if r.refusal is None]
    cited = [c for r in answered for c in r.cited_sources]
    generated = [r for r in results if r.prompt_tokens > 0]
    latencies = [r.latency_seconds for r in results]
    return {
        "questions": len(results),
        f"hit_rate_at_{top_k}": _ratio(
            sum(1 for r in answerable if r.hit_rank is not None), len(answerable)
        ),
        "mrr": _ratio(
            sum(1 / r.hit_rank for r in answerable if r.hit_rank), len(answerable)
        ),
        "citation_accuracy": _ratio(
            sum(
                1
                for r in answered
                for c in r.cited_sources
                if is_expected(c, r.expected_sources)
            ),
            len(cited),
        ),
        # 거절한 답변 가능 질문은 틀린 답으로 센다.
        "answer_accuracy": _ratio(
            sum(1 for r in answerable if r.judge_correct), len(answerable)
        ),
        "judge_unparsed": sum(
            1 for r in answered if r.judge_correct is None and r.judge_reason
        ),
        "refusal_success_rate": _ratio(
            sum(1 for r in unanswerable if r.refusal), len(unanswerable)
        ),
        "false_refusal_rate": _ratio(
            sum(1 for r in answerable if r.refusal), len(answerable)
        ),
        "permission_violations": sum(r.violations for r in results),
        "permission_questions": sum(1 for r in results if r.type == PERMISSION),
        "latency_p50_seconds": percentile(latencies, 50),
        "latency_p95_seconds": percentile(latencies, 95),
        "total_rate_limit_wait_seconds": sum(
            r.rate_limit_wait_seconds for r in results
        ),
        "llm_calls": len(generated),
        "avg_prompt_tokens": _ratio(
            sum(r.prompt_tokens for r in generated), len(generated)
        ),
        "avg_output_tokens": _ratio(
            sum(r.output_tokens + r.thinking_tokens for r in generated),
            len(generated),
        ),
        "avg_cost_usd_per_question": _ratio(
            sum(estimated_cost_usd(r) for r in results), len(results)
        ),
        "price_date": PRICE_DATE,
    }


def refusal_sweep(
    results: Sequence[QuestionResult], thresholds: Sequence[float] = DEFAULT_SWEEP
) -> list[dict]:
    """거절 기준 점수를 바꿨을 때의 거절 성공률과 오거절률을 1위 점수로 계산한다.

    점수 기준 거절(LOW_SCORE)만 반영한다.
    모델 거절은 LLM을 다시 불러야 알 수 있어 빠진다.
    """
    answerable = [r for r in results if r.type == ANSWERABLE]
    unanswerable = [r for r in results if r.type == UNANSWERABLE]

    def refused(r: QuestionResult, threshold: float) -> bool:
        return r.top_score is None or r.top_score < threshold

    return [
        {
            "threshold": t,
            "refusal_success_rate": _ratio(
                sum(1 for r in unanswerable if refused(r, t)), len(unanswerable)
            ),
            "false_refusal_rate": _ratio(
                sum(1 for r in answerable if refused(r, t)), len(answerable)
            ),
        }
        for t in thresholds
    ]


def result_to_dict(result: QuestionResult) -> dict:
    return asdict(result)


def _ratio(numerator: float, denominator: int) -> float | None:
    return numerator / denominator if denominator else None
