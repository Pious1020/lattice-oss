"""Prompt-boundary secret detection.

The detector reports only pattern names.  Secret values are never attached to
exceptions, which keeps callers from accidentally writing credentials into run
evidence or logs when they render an exception.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class _SecretPattern:
    name: str
    regex: re.Pattern[str]


_VALUE = r"(?:['\"])?[A-Za-z0-9_./+=:@-]{8,}(?:['\"])?"

# Ordered from explicit assignments/headers to token-shaped fallbacks.  The
# Assignment patterns deliberately include provider keys without stable public
# prefixes, including ZAI_API_KEY and CEREBRAS_API_KEY.
PATTERNS = (
    _SecretPattern(
        "api-key-assignment",
        re.compile(
            rf"\b(?:ZAI|CEREBRAS|ANTHROPIC|OPENAI|GOOGLE|GEMINI|MISTRAL|COHERE|GROQ|"
            rf"TOGETHER|FIREWORKS|PERPLEXITY|REPLICATE|HUGGINGFACE)_API_KEY\s*=\s*{_VALUE}",
            re.IGNORECASE,
        ),
    ),
    _SecretPattern(
        "authorization-bearer",
        re.compile(rf"\b(?:authorization\s*:\s*)?Bearer\s+{_VALUE}", re.IGNORECASE),
    ),
    _SecretPattern("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    _SecretPattern("openai-or-anthropic-key", re.compile(r"\bsk-[A-Za-z0-9_-]{3,}")),
    _SecretPattern("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{8,}")),
    _SecretPattern("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    _SecretPattern("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{12,20}\b")),
    _SecretPattern("google-api-key", re.compile(r"\bAIza[A-Za-z0-9_-]{20,}")),
    _SecretPattern("huggingface-token", re.compile(r"\bhf_[A-Za-z0-9]{20,}")),
    _SecretPattern(
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    ),
)


class SecretLeakError(ValueError):
    """Raised before a prompt containing a likely credential can leave the process."""

    def __init__(self, findings: list[str]):
        self.findings = tuple(dict.fromkeys(findings))
        super().__init__(
            "prompt rejected: possible secret pattern(s): " + ", ".join(self.findings)
        )


def scrub_prompt(text: str) -> tuple[str, list[str]]:
    """Mask recognized credentials and return non-sensitive pattern names."""

    clean_text = text
    findings: list[str] = []
    for pattern in PATTERNS:
        if pattern.regex.search(clean_text):
            findings.append(pattern.name)
            clean_text = pattern.regex.sub("[MASKED]", clean_text)
    return clean_text, list(dict.fromkeys(findings))


def assert_clean(text: str) -> None:
    """Reject a prompt containing a recognized credential without echoing it."""

    if not isinstance(text, str):
        raise TypeError("prompt must be text")
    _, findings = scrub_prompt(text)
    if findings:
        raise SecretLeakError(findings)
