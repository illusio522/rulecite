import httpx2
import pytest

from rulecite.gemini import GeminiClient

FAKE_KEY = "test-key-not-real"


def client_with(handler) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(handler))


def test_timeout_is_retried_after_waiting():
    """응답이 오지 않는 시간 초과는 기다렸다가 다시 보낸다."""
    # given
    attempts: list[int] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        attempts.append(1)
        if len(attempts) < 3:
            raise httpx2.ReadTimeout("timed out", request=request)
        return httpx2.Response(200, json={"ok": True})

    waits: list[float] = []
    gemini = GeminiClient(FAKE_KEY, client=client_with(handle), sleep=waits.append)

    # when
    data = gemini.post("/models/m:generateContent", {})

    # then
    assert data == {"ok": True}
    assert len(attempts) == 3
    assert waits == [1.0, 2.0]


def test_timeout_is_raised_after_retries_run_out():
    """재시도 횟수를 다 쓰면 마지막 네트워크 오류를 그대로 올린다."""

    # given
    def handle(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    gemini = GeminiClient(
        FAKE_KEY, client=client_with(handle), max_retries=2, sleep=lambda _: None
    )

    # when / then
    with pytest.raises(httpx2.ConnectError):
        gemini.post("/models/m:generateContent", {})
