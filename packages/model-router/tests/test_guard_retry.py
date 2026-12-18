from __future__ import annotations

import pytest

from model_router.guard import SecretLeakError, assert_clean, scrub_prompt
from model_router.retry import retry_call


def _fixture_text(*parts: str) -> str:
    return "".join(parts)


def test_scrub_prompt_sk_key():
    secret = _fixture_text("sk-", "Proj12345abcde-xyz")
    text = f"Here is a secret: {secret}"
    clean, findings = scrub_prompt(text)
    assert secret not in clean
    assert "[MASKED]" in clean
    assert findings == ["openai-or-anthropic-key"]


def test_scrub_prompt_xoxb_key():
    text = "My Slack token is xoxb-12345-67890-abcdef"
    clean, findings = scrub_prompt(text)
    assert "xoxb-12345-67890-abcdef" not in clean
    assert "[MASKED]" in clean
    assert findings == ["slack-token"]


def test_scrub_prompt_akia_key():
    text = "AWS key is AKIAIOSFODNN7EXAMPLE"
    clean, findings = scrub_prompt(text)
    assert "AKIAIOSFODNN7EXAMPLE" not in clean
    assert "[MASKED]" in clean
    assert findings == ["aws-access-key"]


def test_scrub_prompt_anthropic_key():
    secret = "my-secret-key-val"
    text = _fixture_text("Please set ", "ANTHROPIC_API_KEY", "=", secret)
    clean, findings = scrub_prompt(text)
    assert secret not in clean
    assert "[MASKED]" in clean
    assert findings == ["api-key-assignment"]


def test_scrub_prompt_anthropic_key_quoted():
    secret = "my-secret-key-val"
    text = _fixture_text('Please set ANTHROPIC_API_KEY="', secret, '"')
    clean, findings = scrub_prompt(text)
    assert secret not in clean
    assert "[MASKED]" in clean
    assert findings == ["api-key-assignment"]


def test_assert_clean_raises():
    with pytest.raises(SecretLeakError) as excinfo:
        assert_clean("My OpenAI key: sk-123")
    assert excinfo.value.findings == ("openai-or-anthropic-key",)
    assert "sk-123" not in str(excinfo.value)


def test_assert_clean_passes():
    # Should not raise any exception
    assert_clean("This is a totally normal and clean prompt.")


@pytest.mark.parametrize(
    ("text", "finding"),
    [
        (
            _fixture_text("ZAI_API_KEY", "=", "zai-secret-value"),
            "api-key-assignment",
        ),
        (
            _fixture_text("OPENAI_API_KEY", "=", "sk-", "proj-active-token"),
            "api-key-assignment",
        ),
        ("Authorization: Bearer active-token-value", "authorization-bearer"),
        ("ghp_1234567890abcdefghijklmn", "github-token"),
        ("hf_1234567890abcdefghijklmn", "huggingface-token"),
        ("eyJheader12345.eyJpayload12345.signatur3abc", "jwt"),
    ],
)
def test_common_active_token_shapes_are_masked_without_returning_value(text, finding):
    clean, findings = scrub_prompt(text)
    assert clean == "[MASKED]" or "[MASKED]" in clean
    assert findings == [finding]
    assert text not in findings


def test_retry_transient_success():
    calls = 0
    sleeps: list[float] = []

    def fn():
        nonlocal calls
        calls += 1
        if calls < 3:
            raise TimeoutError("Transient timeout")
        return "success"

    def mock_sleep(seconds: float):
        sleeps.append(seconds)

    result = retry_call(fn, retries=3, sleep_fn=mock_sleep)
    assert result == "success"
    assert calls == 3
    assert sleeps == [0.1, 0.5]


def test_retry_permanent_error_immediate():
    calls = 0
    sleeps: list[float] = []

    def fn():
        nonlocal calls
        calls += 1
        raise ValueError("Permanent ValueError")

    def mock_sleep(seconds: float):
        sleeps.append(seconds)

    with pytest.raises(ValueError) as excinfo:
        retry_call(fn, retries=3, sleep_fn=mock_sleep)

    assert "Permanent ValueError" in str(excinfo.value)
    assert calls == 1
    assert len(sleeps) == 0


def test_retry_transient_exhausted():
    calls = 0
    sleeps: list[float] = []

    def fn():
        nonlocal calls
        calls += 1
        raise ConnectionError("Transient connection error")

    def mock_sleep(seconds: float):
        sleeps.append(seconds)

    with pytest.raises(ConnectionError) as excinfo:
        # retries=2 means 1 initial + 2 retries = 3 attempts total.
        retry_call(fn, retries=2, sleep_fn=mock_sleep)

    assert "Transient connection error" in str(excinfo.value)
    assert calls == 3
    # 2 sleeps should have happened (after 1st attempt, after 2nd attempt)
    assert sleeps == [0.1, 0.5]
