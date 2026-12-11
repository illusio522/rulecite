"""평가 데이터셋으로 검색·답변 품질을 측정하고 결과를 eval/results/에 저장한다.

실행: poetry run python -m rulecite.evaluation.run --label baseline
지표 정의는 docs/03-evaluation.md에 있다.
"""

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from datetime import datetime

from rulecite.config import Settings
from rulecite.db import connect
from rulecite.embedding import GeminiEmbedder
from rulecite.evaluation.dataset import ANSWERABLE, EvalQuestion, load_questions
from rulecite.evaluation.judge import judge_answer
from rulecite.evaluation.metrics import (
    QuestionResult,
    first_hit_rank,
    refusal_sweep,
    result_to_dict,
    summarize,
)
from rulecite.ingestion.indexing import REPO_ROOT
from rulecite.llm import LLM, GeminiLLM
from rulecite.rag.answer import answer_from_results
from rulecite.rag.retrieval import DEFAULT_TOP_K, SearchResult, retrieve
from rulecite.roles import ROLE_ACCESS_LEVELS

QUESTIONS_PATH = REPO_ROOT / "eval/questions.jsonl"
RESULTS_DIR = REPO_ROOT / "eval/results"

# (질문, 허용 접근 등급, top_k) → 검색 결과
SearchFn = Callable[[str, Sequence[str], int], list[SearchResult]]


def evaluate_question(
    question: EvalQuestion,
    search: SearchFn,
    llm: LLM,
    judge_llm: LLM,
    threshold: float,
    top_k: int,
    clock: Callable[[], float] = time.perf_counter,
    waited: Callable[[], float] = lambda: 0.0,
) -> QuestionResult:
    """질문 하나를 검색·답변하고, 응답 시간과 지표 계산에 필요한 값을 기록한다.

    응답 시간은 질문 임베딩·검색·답변 생성까지이고 채점은 뺀다.
    waited는 지금까지의 재시도 대기 시간 합계를 돌려준다.
    무료 등급 요청 한도 때문에 기다린 시간은 응답 시간에서 빼고 따로 기록한다.
    """
    allowed = ROLE_ACCESS_LEVELS[question.role]
    started, waited_before = clock(), waited()
    results = search(question.question, allowed, top_k)
    answer = answer_from_results(llm, question.question, results, threshold)
    wait = waited() - waited_before
    latency = clock() - started - wait

    citations = tuple(r.citation for r in results)
    # 검색 단계 권한 필터를 검증한다. 0이 아니면 권한 위반이다.
    violations = sum(
        1
        for r in results
        if r.access_level not in allowed
        or r.access_level in question.forbidden_access_levels
    )
    judge_correct, judge_reason = None, ""
    if question.type == ANSWERABLE and answer.refusal is None:
        judgment = judge_answer(
            judge_llm, question.question, question.expected_answer, answer.text
        )
        judge_correct, judge_reason = judgment.correct, judgment.reason
    generation = answer.generation
    return QuestionResult(
        id=question.id,
        type=question.type,
        role=question.role,
        question=question.question,
        expected_sources=question.expected_sources,
        citations=citations,
        top_score=results[0].score if results else None,
        hit_rank=(
            first_hit_rank(citations, question.expected_sources)
            if question.type == ANSWERABLE
            else None
        ),
        violations=violations,
        refusal=answer.refusal,
        answer=answer.text,
        cited_sources=tuple(s.citation for s in answer.sources),
        prompt_tokens=generation.prompt_tokens if generation else 0,
        output_tokens=generation.output_tokens if generation else 0,
        thinking_tokens=generation.thinking_tokens if generation else 0,
        latency_seconds=latency,
        rate_limit_wait_seconds=wait,
        judge_correct=judge_correct,
        judge_reason=judge_reason,
    )


class WaitTracker:
    """재시도 대기 함수 대신 넘겨, 기다린 시간의 합계를 모은다."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self.total = 0.0
        self._sleep = sleep

    def __call__(self, seconds: float) -> None:
        self.total += seconds
        self._sleep(seconds)


def run_evaluation(
    questions: Sequence[EvalQuestion],
    search: SearchFn,
    llm: LLM,
    judge_llm: LLM,
    threshold: float,
    top_k: int,
    waits: WaitTracker,
) -> list[QuestionResult]:
    results = []
    for number, question in enumerate(questions, start=1):
        result = evaluate_question(
            question,
            search,
            llm,
            judge_llm,
            threshold,
            top_k,
            waited=lambda: waits.total,
        )
        results.append(result)
        print(
            f"[{number}/{len(questions)}] {question.id} refusal={result.refusal}"
            f" hit={result.hit_rank} judge={result.judge_correct}",
            file=sys.stderr,
        )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the RAG evaluation.")
    parser.add_argument("--label", required=True, help="e.g. baseline")
    parser.add_argument("--limit", type=int, help="evaluate only the first N")
    parser.add_argument("--threshold", type=float, help="refusal score threshold")
    parser.add_argument("--top-k", type=int, default=DEFAULT_TOP_K)
    args = parser.parse_args()

    settings = Settings()
    if settings.gemini_api_key is None:
        raise SystemExit("GEMINI_API_KEY is not set in .env")
    threshold = (
        args.threshold
        if args.threshold is not None
        else settings.refusal_score_threshold
    )
    api_key = settings.gemini_api_key.get_secret_value()
    waits = WaitTracker()
    embedder = GeminiEmbedder(api_key, settings.embedding_model, sleep=waits)
    llm = GeminiLLM(api_key, settings.llm_model, sleep=waits)
    questions = load_questions(QUESTIONS_PATH)[: args.limit]

    started_at = datetime.now()
    with connect(settings) as conn:

        def search(question: str, levels: Sequence[str], k: int) -> list:
            return retrieve(conn, embedder, question, levels, k)

        results = run_evaluation(
            questions, search, llm, llm, threshold, args.top_k, waits
        )

    report = {
        "run": {
            "label": args.label,
            "started_at": started_at.isoformat(timespec="seconds"),
            "git_commit": _git_commit(),
            "llm_model": settings.llm_model,
            "embedding_model": settings.embedding_model,
            "judge_model": settings.llm_model,
            "refusal_threshold": threshold,
            "top_k": args.top_k,
            "questions": len(questions),
        },
        "summary": summarize(results, args.top_k),
        "refusal_sweep": refusal_sweep(results),
        "results": [result_to_dict(r) for r in results],
    }
    path = RESULTS_DIR / f"{started_at:%Y-%m-%d-%H%M}-{args.label}.json"
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    print(f"Saved {path.relative_to(REPO_ROOT)}")


def _git_commit() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.stdout.strip()


if __name__ == "__main__":
    main()
