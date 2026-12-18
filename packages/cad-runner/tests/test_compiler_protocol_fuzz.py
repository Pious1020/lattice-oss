from __future__ import annotations

import json

import pytest

from cad_runner.compiler import _decode_process
from cad_runner.containment import ContainedProcessResult


def _process(
    stdout: str,
    *,
    stderr: str = "",
    returncode: int = 0,
    output_truncated: bool = False,
) -> ContainedProcessResult:
    return ContainedProcessResult(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        timed_out=False,
        backend="fuzz-boundary",
        output_truncated=output_truncated,
    )


MALFORMED_PAYLOADS = [
    "",
    "\n",
    "null\n",
    "[]\n",
    "true\n",
    "0\n",
    "{}\n",
    "{\n",
    "not json\n",
    "{}\n{}\n",
    " \n{}\n",
    json.dumps({"status": "ok"}) + "\n",
    json.dumps({"status": "ok", "outputs": None}) + "\n",
    json.dumps({"status": "ok", "outputs": {}}) + "\n",
    json.dumps(
        {
            "status": "ok",
            "outputs": {
                "step": "raw_geometry.step",
                "stl": "raw_geometry.stl",
                "gltf": "unexpected.gltf",
            },
        }
    )
    + "\n",
    json.dumps(
        {
            "status": "ok",
            "outputs": {
                "step": "../raw_geometry.step",
                "stl": "raw_geometry.stl",
            },
        }
    )
    + "\n",
    json.dumps(
        {
            "status": "success",
            "outputs": {
                "step": "raw_geometry.step",
                "stl": "raw_geometry.stl",
            },
        }
    )
    + "\n",
    json.dumps({"status": "error"}) + "\n",
    json.dumps({"status": "error", "error_type": "Bad", "error": 1}) + "\n",
    json.dumps({"status": "error", "error_type": 1, "error": "bad"}) + "\n",
    json.dumps({"status": "error", "error_type": "", "error": "bad"}) + "\n",
    json.dumps({"status": "error", "error_type": "Bad-Type", "error": "bad"})
    + "\n",
    json.dumps({"status": "error", "error_type": "Bad", "error": ""}) + "\n",
    json.dumps(
        {"status": "error", "error_type": "Bad", "error": "bad", "extra": True}
    )
    + "\n",
    '{"status":"ok","outputs":NaN}\n',
    "[" * 2_000 + "]" * 2_000 + "\n",
    "\x00\n",
    "☃\n",
    '{"outputs":{"step":"raw_geometry.step","stl":"raw_geometry.stl"},'
    '"status":"ok"}',
    ' {"outputs":{"step":"raw_geometry.step","stl":"raw_geometry.stl"},'
    '"status":"ok"}\n',
]


@pytest.mark.parametrize("stdout", MALFORMED_PAYLOADS)
def test_malformed_protocol_corpus_always_fails_closed(stdout: str) -> None:
    result = _decode_process(_process(stdout))

    assert not result.ok
    assert result.status == "protocol_error"
    assert result.error_type in {"BadJSON", "InvalidProtocol"}
    assert result.containment_backend == "fuzz-boundary"


@pytest.mark.parametrize(
    "stderr",
    ["warning", "\n", "native warning\n" * 100, "☃"],
)
def test_any_stderr_on_zero_exit_fails_closed(stderr: str) -> None:
    result = _decode_process(
        _process(
            '{"outputs":{"step":"raw_geometry.step",'
            '"stl":"raw_geometry.stl"},"status":"ok"}\n',
            stderr=stderr,
        )
    )

    assert result.status == "protocol_error"
    assert result.error_type == "UnexpectedStderr"


def test_exact_error_protocol_remains_actionable() -> None:
    result = _decode_process(
        _process(
            json.dumps(
                {
                    "status": "error",
                    "error_type": "RecipeContractError",
                    "error": "build returned no geometry",
                },
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        )
    )

    assert result.status == "exec_error"
    assert result.error_type == "RecipeContractError"
    assert result.error == "build returned no geometry"


def test_oversized_unicode_protocol_is_bounded_before_json_decode() -> None:
    result = _decode_process(_process("☃" * 2_000))

    assert result.status == "protocol_error"
    assert result.error_type == "OutputTooLarge"


def test_output_truncation_is_never_treated_as_a_valid_prefix() -> None:
    result = _decode_process(
        _process(
            '{"outputs":{"step":"raw_geometry.step",'
            '"stl":"raw_geometry.stl"},"status":"ok"}\n',
            output_truncated=True,
        )
    )

    assert result.status == "protocol_error"
    assert result.error_type == "OutputTooLarge"


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    [("\ud800\n", ""), ("", "\udfff")],
    ids=["stdout", "stderr"],
)
def test_lone_surrogates_are_structured_as_bad_encoding(
    stdout: str, stderr: str
) -> None:
    result = _decode_process(_process(stdout, stderr=stderr))

    assert result.status == "protocol_error"
    assert result.error_type == "BadEncoding"
    assert result.containment_backend == "fuzz-boundary"
