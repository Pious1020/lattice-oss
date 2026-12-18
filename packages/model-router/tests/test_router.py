from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from model_router.calllog import CallLogError
from model_router.clients.cerebras_client import CerebrasModel, MissingCerebrasKeyError
from model_router.clients.zai_client import ZAIModel
from model_router import governance
from model_router.governance import LedgerStateError
from model_router.guard import SecretLeakError
from model_router.router import (
    PRICES,
    BudgetExceeded,
    InvalidModelUsage,
    Ledger,
    MockModel,
    RoutedModel,
    Router,
    TIERS,
    normalize_completion,
)


def test_normalize_completion_accepts_three_and_four_tuples() -> None:
    assert normalize_completion(("ok", 1, 2)) == ("ok", 1, 2, None)
    assert normalize_completion(("ok", 1, 2, 0)) == ("ok", 1, 2, 0)

    with pytest.raises(ValueError, match="3-tuple or 4-tuple"):
        normalize_completion(("ok", 1, 2, 0, 99))


class CountingModel:
    model_id = "counting-model"

    def __init__(self, result=("ok", 1, 1)) -> None:
        self.calls = 0
        self.result = result

    def complete(self, _prompt: str, _max_tokens: int):
        self.calls += 1
        return self.result


class BoundedRecordingModel:
    model_id = "bounded-recording-model"
    bounded_completion_version = 1

    def __init__(self, result=("ok", 1, 1)) -> None:
        self.result = result
        self.calls: list[tuple[str, int, Any, float]] = []

    def complete_bounded(
        self,
        prompt: str,
        max_tokens: int,
        *,
        cancel: Any,
        deadline: float,
    ) -> tuple[str, int, int]:
        self.calls.append((prompt, max_tokens, cancel, deadline))
        return self.result


class BoundedMultimodalRecordingModel:
    model_id = "bounded-vision-model"
    bounded_multimodal_completion_version = 1

    def __init__(self, result=("vision-ok", 12, 7)) -> None:
        self.result = result
        self.calls: list[
            tuple[str, list[tuple[str, str, bytes]], int, Any, float]
        ] = []

    def complete_multimodal_bounded(
        self,
        prompt: str,
        images: list[tuple[str, str, bytes]],
        max_tokens: int,
        *,
        cancel: Any,
        deadline: float,
    ) -> tuple[str, int, int]:
        self.calls.append((prompt, images, max_tokens, cancel, deadline))
        return self.result


def router_at(tmp_path, *, cap_usd=25.0, models=None) -> Router:
    ledger = Ledger(cap_usd=cap_usd, path=tmp_path / "budget.json")
    return Router(ledger=ledger, models=models)


def test_escalation_chain(monkeypatch, tmp_path):
    monkeypatch.delenv("ZAI_API_KEY", raising=False)
    router = router_at(tmp_path)
    assert router.model_for("cad_repair", attempt=0)[0] == "mid"
    assert router.model_for("cad_repair", attempt=1)[0] == "mid"
    assert router.model_for("cad_repair", attempt=2)[0] == "strong"
    assert router.model_for("cad_repair", attempt=9)[0] == "strong"


def test_budget_cap_refuses_before_call(tmp_path):
    model = CountingModel()
    router = router_at(tmp_path, cap_usd=0.000001, models={"mid": model})
    with pytest.raises(BudgetExceeded):
        router.call("cad_generation", "make a plate " * 100)
    assert router.ledger.calls == []
    assert model.calls == 0


def test_bounded_call_propagates_exact_stop_domain_and_usage(tmp_path):
    model = BoundedRecordingModel()
    router = router_at(tmp_path, models={"cheap": model})
    cancel = threading.Event()

    result = router.call_with_usage_bounded(
        "research_summary",
        "bounded prompt",
        max_tokens=8,
        cancel=cancel,
        deadline=50.0,
        monotonic=lambda: 10.0,
    )

    assert result == ("ok", 1, 1)
    assert model.calls == [("bounded prompt", 8, cancel, 50.0)]
    assert router.ledger.calls[0]["task"] == "research_summary"


def test_bounded_call_refuses_legacy_model_before_budget_or_audit(tmp_path):
    model = CountingModel()
    router = router_at(tmp_path, models={"cheap": model})

    with pytest.raises(TypeError, match="does not support bounded"):
        router.call_with_usage_bounded(
            "research_summary",
            "bounded prompt",
            cancel=threading.Event(),
            deadline=50.0,
            monotonic=lambda: 10.0,
        )

    assert model.calls == 0
    assert router.ledger.spent_usd == 0.0
    assert router.ledger.reserved_usd == 0.0
    assert not router.audit.path.exists()


def test_bounded_call_rejects_provider_result_after_inflight_cancel(tmp_path):
    entered = threading.Event()
    release = threading.Event()

    class BlockingBoundedModel(BoundedRecordingModel):
        def complete_bounded(
            self,
            prompt: str,
            max_tokens: int,
            *,
            cancel: Any,
            deadline: float,
        ) -> tuple[str, int, int]:
            entered.set()
            assert release.wait(timeout=5)
            return super().complete_bounded(
                prompt,
                max_tokens,
                cancel=cancel,
                deadline=deadline,
            )

    model = BlockingBoundedModel()
    router = router_at(tmp_path, models={"cheap": model})
    cancel = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            router.call_with_usage_bounded,
            "research_summary",
            "bounded prompt",
            max_tokens=8,
            cancel=cancel,
            deadline=50.0,
            monotonic=lambda: 10.0,
        )
        assert entered.wait(timeout=5)
        cancel.set()
        release.set()
        with pytest.raises(TimeoutError, match="canceled during invocation"):
            future.result(timeout=5)

    # An indeterminate in-flight failure consumes the full reservation and is
    # durably audited as failed rather than refunded optimistically.
    assert router.ledger.spent_usd > 0.0
    assert router.ledger.reserved_usd == 0.0
    entries = [
        json.loads(line) for line in router.audit.path.read_text().splitlines()
    ]
    assert [entry["event"] for entry in entries] == ["started", "failed"]


def test_bounded_multimodal_call_uses_explicit_vision_tier_and_exact_settlement(
    tmp_path,
) -> None:
    text_model = CountingModel()
    vision_model = BoundedMultimodalRecordingModel()
    router = router_at(
        tmp_path,
        models={"cheap": text_model, "mid": text_model, "vision": vision_model},
    )
    cancel = threading.Event()
    images = [("iso", "image/png", b"png-fixture")]

    result = router.call_multimodal_with_usage_bounded(
        "vision_inspection",
        "Inspect the canonical view.",
        images,
        max_tokens=32,
        cancel=cancel,
        deadline=50.0,
        monotonic=lambda: 10.0,
    )

    assert result == ("vision-ok", 12, 7)
    assert vision_model.calls == [
        ("Inspect the canonical view.", images, 32, cancel, 50.0)
    ]
    assert text_model.calls == 0
    assert PRICES["vision"] == (1.2, 4.1)
    exact_cost = 12 * 1.2 / 1e6 + 7 * 4.1 / 1e6
    assert router.ledger.total_spent_usd == pytest.approx(exact_cost)
    assert router.ledger.reserved_usd == 0.0
    # `model_id` is recorded so a call can be repriced from its own record. This model
    # has no published rate, so it keeps the conservative `vision` tier price -- the
    # unchanged `usd` above is what asserts that fallback still holds.
    assert router.ledger.calls == [
        {
            "task": "vision_inspection",
            "tier": "vision",
            "model_id": "bounded-vision-model",
            "in": 12,
            "out": 7,
            "usd": round(exact_cost, 6),
        }
    ]
    entries = [
        json.loads(line)
        for line in router.audit.path.read_text(encoding="utf-8").splitlines()
    ]
    assert [entry["event"] for entry in entries] == ["started", "succeeded"]
    assert {entry["tier"] for entry in entries} == {"vision"}
    assert {entry["model_id"] for entry in entries} == {"bounded-vision-model"}
    assert entries[1]["usd"] == pytest.approx(exact_cost)
    assert entries[0]["reserved_usd"] > exact_cost


def test_bounded_multimodal_reservation_and_started_audit_precede_invocation(
    tmp_path,
) -> None:
    observed: dict[str, Any] = {}

    class ObservingVisionModel(BoundedMultimodalRecordingModel):
        def complete_multimodal_bounded(
            self,
            prompt: str,
            images: list[tuple[str, str, bytes]],
            max_tokens: int,
            *,
            cancel: Any,
            deadline: float,
        ) -> tuple[str, int, int]:
            observed["reserved_usd"] = router.ledger.reserved_usd
            observed["events"] = [
                json.loads(line)["event"]
                for line in router.audit.path.read_text(encoding="utf-8").splitlines()
            ]
            return super().complete_multimodal_bounded(
                prompt,
                images,
                max_tokens,
                cancel=cancel,
                deadline=deadline,
            )

    model = ObservingVisionModel()
    router = router_at(tmp_path, models={"vision": model})

    router.call_multimodal_with_usage_bounded(
        "vision_inspection",
        "Inspect.",
        [("iso", "image/png", b"png")],
        max_tokens=16,
        cancel=threading.Event(),
        deadline=50.0,
        monotonic=lambda: 10.0,
    )

    assert observed["reserved_usd"] > 0.0
    assert observed["events"] == ["started"]


def test_bounded_multimodal_failure_is_audited_and_consumes_full_reservation(
    tmp_path,
) -> None:
    class FailingVisionModel(BoundedMultimodalRecordingModel):
        def complete_multimodal_bounded(self, *args, **kwargs):
            super().complete_multimodal_bounded(*args, **kwargs)
            raise RuntimeError("indeterminate provider failure")

    model = FailingVisionModel()
    router = router_at(tmp_path, models={"vision": model})

    with pytest.raises(RuntimeError, match="indeterminate provider failure"):
        router.call_multimodal_with_usage_bounded(
            "vision_inspection",
            "Inspect.",
            [("iso", "image/png", b"png")],
            max_tokens=16,
            cancel=threading.Event(),
            deadline=50.0,
            monotonic=lambda: 10.0,
        )

    entries = [
        json.loads(line)
        for line in router.audit.path.read_text(encoding="utf-8").splitlines()
    ]
    assert [entry["event"] for entry in entries] == ["started", "failed"]
    assert entries[1]["error_type"] == "RuntimeError"
    assert router.ledger.total_spent_usd == pytest.approx(
        entries[0]["reserved_usd"]
    )
    assert router.ledger.reserved_usd == 0.0
    assert router.ledger.calls == []


def test_bounded_multimodal_rejects_result_after_inflight_cancel(tmp_path) -> None:
    entered = threading.Event()
    release = threading.Event()

    class BlockingVisionModel(BoundedMultimodalRecordingModel):
        def complete_multimodal_bounded(
            self,
            prompt: str,
            images: list[tuple[str, str, bytes]],
            max_tokens: int,
            *,
            cancel: Any,
            deadline: float,
        ) -> tuple[str, int, int]:
            entered.set()
            assert release.wait(timeout=5)
            return super().complete_multimodal_bounded(
                prompt,
                images,
                max_tokens,
                cancel=cancel,
                deadline=deadline,
            )

    model = BlockingVisionModel()
    router = router_at(tmp_path, models={"vision": model})
    cancel = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            router.call_multimodal_with_usage_bounded,
            "vision_inspection",
            "Inspect.",
            [("iso", "image/png", b"png")],
            max_tokens=16,
            cancel=cancel,
            deadline=50.0,
            monotonic=lambda: 10.0,
        )
        assert entered.wait(timeout=5)
        cancel.set()
        release.set()
        with pytest.raises(TimeoutError, match="canceled during invocation"):
            future.result(timeout=5)

    entries = [
        json.loads(line)
        for line in router.audit.path.read_text(encoding="utf-8").splitlines()
    ]
    assert [entry["event"] for entry in entries] == ["started", "failed"]
    assert router.ledger.total_spent_usd == pytest.approx(
        entries[0]["reserved_usd"]
    )
    assert router.ledger.reserved_usd == 0.0


def test_bounded_multimodal_refuses_missing_capability_before_governance(tmp_path) -> None:
    model = CountingModel()
    router = router_at(tmp_path, models={"vision": model})

    with pytest.raises(TypeError, match="bounded multimodal completion v1"):
        router.call_multimodal_with_usage_bounded(
            "vision_inspection",
            "Inspect.",
            [("iso", "image/png", b"png")],
            cancel=threading.Event(),
            deadline=50.0,
            monotonic=lambda: 10.0,
        )

    assert model.calls == 0
    assert router.ledger.total_spent_usd == 0.0
    assert router.ledger.reserved_usd == 0.0
    assert not router.audit.path.exists()


@pytest.mark.parametrize(
    "result",
    [
        ("ok", True, 1),
        ("ok", 100_000, 1),
        ("ok", 1, 9),
        (b"not text", 1, 1),
    ],
)
def test_bounded_multimodal_rejects_invalid_or_out_of_bounds_usage(
    tmp_path, result
) -> None:
    model = BoundedMultimodalRecordingModel(result=result)
    router = router_at(tmp_path, models={"vision": model})

    with pytest.raises(InvalidModelUsage, match="vision model"):
        router.call_multimodal_with_usage_bounded(
            "vision_inspection",
            "Inspect.",
            [("iso", "image/png", b"png")],
            max_tokens=8,
            cancel=threading.Event(),
            deadline=50.0,
            monotonic=lambda: 10.0,
        )

    entries = [
        json.loads(line)
        for line in router.audit.path.read_text(encoding="utf-8").splitlines()
    ]
    assert [entry["event"] for entry in entries] == ["started", "failed"]
    assert router.ledger.total_spent_usd == pytest.approx(
        entries[0]["reserved_usd"]
    )


@pytest.mark.parametrize(
    ("images", "max_tokens", "message"),
    [
        ([], 8, "between 1 and 7"),
        ([("iso", "image/png", b"a"), ("iso", "image/png", b"b")], 8, "duplicated"),
        ([("iso", "image/gif", b"a")], 8, "PNG or JPEG"),
        ([("iso", "image/png", b"")], 8, "per-image bound"),
        ([("iso", "image/png", b"a")], 0, "positive integer"),
    ],
)
def test_bounded_multimodal_validates_bounds_before_budget_or_provider(
    tmp_path, images, max_tokens, message
) -> None:
    model = BoundedMultimodalRecordingModel()
    router = router_at(tmp_path, models={"vision": model})

    with pytest.raises(ValueError, match=message):
        router.call_multimodal_with_usage_bounded(
            "vision_inspection",
            "Inspect.",
            images,
            max_tokens=max_tokens,
            cancel=threading.Event(),
            deadline=50.0,
            monotonic=lambda: 10.0,
        )

    assert model.calls == []
    assert router.ledger.total_spent_usd == 0.0
    assert router.ledger.reserved_usd == 0.0
    assert not router.audit.path.exists()


def test_ledger_accumulates(tmp_path):
    router = router_at(tmp_path, models={"cheap": MockModel("ok")})
    router.call("bom_cleanup", "clean this bom please")
    assert router.ledger.spent_usd > 0
    assert router.ledger.calls[0]["task"] == "bom_cleanup"


def test_glm_tiers_and_no_key_mock_fallback(monkeypatch, tmp_path):
    monkeypatch.delenv("ZAI_API_KEY", raising=False)
    assert TIERS["cheap"] == "glm-5.2"
    assert TIERS["mid"] == "glm-5.2"

    router = router_at(tmp_path)
    assert isinstance(router.model_for("bom_cleanup")[1], MockModel)
    assert isinstance(router.model_for("cad_generation")[1], MockModel)


def test_code_authoring_role_resolves_to_gpt_oss_on_cerebras(monkeypatch, tmp_path):
    monkeypatch.setenv("CEREBRAS_API_KEY", "cerebras-test-key")

    tier, model = router_at(tmp_path).model_for("cad_authoring")

    assert tier == "mid"
    assert isinstance(model, CerebrasModel)
    assert model.model_id == "gpt-oss-120b"


def test_code_authoring_role_never_falls_back_without_cerebras(monkeypatch, tmp_path):
    monkeypatch.delenv("CEREBRAS_API_KEY", raising=False)
    monkeypatch.setenv("ZAI_API_KEY", "zai-test-key")

    with pytest.raises(MissingCerebrasKeyError, match="CEREBRAS_API_KEY is required"):
        router_at(tmp_path).model_for("cad_authoring")


def test_zai_key_selects_zai_client(monkeypatch, tmp_path):
    monkeypatch.setenv("ZAI_API_KEY", "test-zai-key")

    router = router_at(tmp_path)
    cheap = router.model_for("bom_cleanup")[1]
    mid = router.model_for("cad_generation")[1]

    assert isinstance(cheap, ZAIModel)
    assert isinstance(mid, ZAIModel)
    assert cheap.model_id == "glm-5.2"
    assert mid.model_id == "glm-5.2"


def test_strong_model_reads_environment_at_selection_time(monkeypatch, tmp_path):
    monkeypatch.setenv("ZAI_API_KEY", "test-zai-key")
    monkeypatch.setenv("LATTICE_STRONG_MODEL", "glm-strong-test")

    model = router_at(tmp_path).model_for("design_review")[1]

    assert isinstance(model, ZAIModel)
    assert model.model_id == "glm-strong-test"


def test_secret_boundary_refuses_without_audit_or_provider_call(tmp_path):
    model = CountingModel()
    router = router_at(tmp_path, models={"mid": model})
    secret = "zai-super-secret-value"

    with pytest.raises(SecretLeakError) as exc_info:
        router.call("cad_generation", f"ZAI_API_KEY={secret}")

    assert secret not in str(exc_info.value)
    assert model.calls == 0
    assert not router.audit.path.exists()
    assert router.ledger.spent_usd == 0.0


def test_budget_is_authoritative_across_router_restarts(tmp_path):
    path = tmp_path / "budget.json"
    first = Router(
        ledger=Ledger(cap_usd=0.000018, path=path),
        models={"mid": CountingModel()},
    )
    assert first.call("cad_generation", "x", max_tokens=1) == "ok"

    second_model = CountingModel()
    second = Router(
        ledger=Ledger(cap_usd=0.000018, path=path),
        models={"mid": second_model},
    )
    with pytest.raises(BudgetExceeded):
        second.call("cad_generation", "x", max_tokens=1)

    assert second.ledger.spent_usd == 0.0
    assert second.ledger.total_spent_usd == pytest.approx(0.000018)
    assert second_model.calls == 0


def test_concurrent_routers_cannot_overspend_shared_budget(tmp_path):
    path = tmp_path / "budget.json"
    entered = threading.Event()
    release = threading.Event()

    class BlockingModel(CountingModel):
        def complete(self, prompt: str, max_tokens: int):
            entered.set()
            assert release.wait(timeout=5)
            return super().complete(prompt, max_tokens)

    first_model = BlockingModel()
    second_model = CountingModel()
    first = Router(
        ledger=Ledger(cap_usd=0.000018, path=path), models={"mid": first_model}
    )
    second = Router(
        ledger=Ledger(cap_usd=0.000018, path=path), models={"mid": second_model}
    )

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(first.call, "cad_generation", "x", 0, 1)
        assert entered.wait(timeout=5)
        with pytest.raises(BudgetExceeded):
            second.call("cad_generation", "x", max_tokens=1)
        release.set()
        assert future.result(timeout=5) == "ok"

    assert first_model.calls == 1
    assert second_model.calls == 0
    assert Ledger(cap_usd=0.000018, path=path).total_spent_usd == pytest.approx(
        0.000018
    )


def test_corrupt_ledger_fails_closed_before_provider_call(tmp_path):
    path = tmp_path / "budget.json"
    path.write_text("not-json\n", encoding="utf-8")

    with pytest.raises(LedgerStateError, match="corrupt"):
        Ledger(path=path)


def test_unwritable_budget_update_fails_before_provider_call(monkeypatch, tmp_path):
    model = CountingModel()
    router = router_at(tmp_path, models={"mid": model})

    def fail_replace(_source, _destination):
        raise OSError("injected write failure")

    monkeypatch.setattr(governance.os, "replace", fail_replace)
    with pytest.raises(LedgerStateError, match="not durably writable"):
        router.call("cad_generation", "clean prompt", max_tokens=1)

    assert model.calls == 0
    assert router.ledger.spent_usd == 0.0
    assert router.ledger.reserved_usd == 0.0


def test_corrupt_audit_cancels_pre_call_reservation(tmp_path):
    model = CountingModel()
    router = router_at(tmp_path, models={"mid": model})
    router.audit.path.write_text("not-json\n", encoding="utf-8")

    with pytest.raises(CallLogError, match="invalid JSON"):
        router.call("cad_generation", "clean prompt", max_tokens=1)

    assert model.calls == 0
    assert router.ledger.spent_usd == 0.0
    assert router.ledger.reserved_usd == 0.0


def test_audit_contains_hashes_but_not_prompt_output_or_error_values(tmp_path):
    prompt = "clean unique prompt material"
    output = "unique generated output material"
    model = CountingModel((output, 2, 3))
    router = router_at(tmp_path, models={"mid": model})

    assert router.call("cad_generation", prompt, max_tokens=3) == output
    raw = router.audit.path.read_text(encoding="utf-8")
    entries = [json.loads(line) for line in raw.splitlines()]

    assert [entry["event"] for entry in entries] == ["started", "succeeded"]
    assert prompt not in raw
    assert output not in raw
    assert entries[0]["prompt_sha256"] == entries[1]["prompt_sha256"]
    assert "output_sha256" in entries[1]


def test_routed_model_uses_explicit_per_operation_attempts(tmp_path):
    model = CountingModel()
    router = router_at(tmp_path, models={"mid": model, "strong": model})
    routed = RoutedModel(router, task="cad_generation", model_id=model.model_id)

    routed.complete_at_attempt("first", max_tokens=1, attempt=0)
    routed.complete_at_attempt("repair", max_tokens=1, attempt=1)
    routed.complete("new operation", max_tokens=1)

    assert [call["tier"] for call in router.ledger.calls] == ["mid", "strong", "mid"]


def test_external_provider_call_is_reserved_audited_and_byte_accounted(tmp_path):
    router = router_at(tmp_path)
    request_marker = "unique external request material"
    response_marker = "unique external response material"
    calls = 0

    def invoke():
        nonlocal calls
        calls += 1
        return {"result": response_marker}

    result = router.call_external_provider(
        "research_summary",
        provider_id="fixture.web",
        operation="web.search",
        request_payload={"query": request_marker},
        invoke=invoke,
    )

    assert result == {"result": response_marker}
    assert calls == 1
    assert router.ledger.spent_usd == 0.0
    assert router.ledger.reserved_usd == 0.0
    assert router.ledger.calls == [
        {
            "task": "research_summary",
            "tier": "external",
            "usage_unit": "bytes",
            "request_bytes": 44,
            "response_bytes": 46,
            "usd": 0.0,
        }
    ]
    raw = router.audit.path.read_text(encoding="utf-8")
    entries = [json.loads(line) for line in raw.splitlines()]
    assert [entry["event"] for entry in entries] == ["started", "succeeded"]
    assert entries[0]["call_id"] == entries[1]["call_id"]
    assert entries[0]["provider_id"] == "fixture.web"
    assert entries[1]["operation"] == "web.search"
    assert "request_sha256" in entries[0]
    assert "response_sha256" in entries[1]
    assert request_marker not in raw
    assert response_marker not in raw


@pytest.mark.parametrize(
    ("value", "error_type"),
    [
        ([], TypeError),
        ({"value": "x" * 200}, ValueError),
    ],
)
def test_external_provider_failure_is_audited_and_consumes_reservation(
    tmp_path, value, error_type
):
    router = router_at(tmp_path)

    with pytest.raises(error_type):
        router.call_external_provider(
            "research_summary",
            provider_id="fixture.web",
            operation="web.read",
            request_payload={"url": "https://example.test/"},
            invoke=lambda: value,
            max_response_bytes=32,
        )

    assert router.ledger.total_spent_usd == pytest.approx(0.000000001)
    assert router.ledger.reserved_usd == 0.0
    entries = [
        json.loads(line)
        for line in router.audit.path.read_text(encoding="utf-8").splitlines()
    ]
    assert [entry["event"] for entry in entries] == ["started", "failed"]
    assert entries[-1]["error_type"] == error_type.__name__


def test_external_provider_secret_is_rejected_before_reservation_or_invoke(tmp_path):
    router = router_at(tmp_path)
    invoked = False

    def invoke():
        nonlocal invoked
        invoked = True
        return {}

    with pytest.raises(SecretLeakError):
        router.call_external_provider(
            "research_summary",
            provider_id="fixture.web",
            operation="web.search",
            request_payload={
                "query": "ZAI_API_KEY" + "=" + "zai-super-secret-value"
            },
            invoke=invoke,
        )

    assert invoked is False
    assert router.ledger.total_spent_usd == 0.0
    assert router.ledger.reserved_usd == 0.0
    assert not router.audit.path.exists()


# ---------------------------------------------------------------------------
# The authoring model reaching the path that actually writes geometry
#
# `model_for` tested `task == "cad_authoring"`, so LATTICE_AUTHORING_MODEL reached
# exactly that task. Measured 2026-08-01 over the 8,876-row durable receipt log,
# `cad_authoring` is FOUR calls and $0.0013 of $307.04 lifetime spend, while the
# path that writes geometry is `generation_loop/engine.py:462` asking for
# `cad_generation`. The setting had been pointed at a dead branch, and nothing
# reported it, because a knob that turns nothing raises no error.
# ---------------------------------------------------------------------------


def test_cad_generation_takes_the_authoring_model(monkeypatch, tmp_path):
    """The whole point: the geometry-writing task follows the authoring setting.

    Before this wiring the assertion below read `glm-5.2`, the plain mid tier.
    """

    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", "gemini")
    monkeypatch.setenv("LATTICE_AUTHORING_PROVIDER", "gemini")
    monkeypatch.setenv("LATTICE_AUTHORING_MODEL", "gemini-3.5-flash-lite")

    tier, model = router_at(tmp_path).model_for("cad_generation")

    assert tier == "mid"
    assert model.model_id == "gemini-3.5-flash-lite"


def test_the_authoring_model_does_not_leak_to_other_tasks_on_that_tier(
    monkeypatch, tmp_path
):
    """`planning` is also tier mid and must be untouched.

    Sharing the tier's cache entry would have handed the authoring model to whichever
    task asked second, or handed this task whichever model was built first.
    """

    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", "gemini")
    monkeypatch.setenv("LATTICE_AUTHORING_PROVIDER", "gemini")
    monkeypatch.setenv("LATTICE_AUTHORING_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("LATTICE_GEMINI_MODEL", "gemini-3.6-flash")

    router = router_at(tmp_path)
    generation = router.model_for("cad_generation")[1]
    planning = router.model_for("planning")[1]

    assert generation.model_id == "gemini-3.5-flash-lite"
    assert planning.model_id == "gemini-3.6-flash"


def test_a_cross_provider_authoring_model_is_never_substituted(monkeypatch, tmp_path):
    """A model id is meaningless outside its provider.

    Proven to FAIL on bad input rather than pass on good: handing a Cerebras model id
    to a ZAI client would produce a client claiming to run a model that provider has
    never heard of, and receipts recording a model that never ran -- worse than the
    routing defect the override exists to fix.
    """

    monkeypatch.setenv("ZAI_API_KEY", "test-zai-key")
    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", "zai")
    monkeypatch.setenv("LATTICE_AUTHORING_PROVIDER", "cerebras")
    monkeypatch.setenv("LATTICE_AUTHORING_MODEL", "gpt-oss-120b")

    model = router_at(tmp_path).model_for("cad_generation")[1]

    assert isinstance(model, ZAIModel)
    assert model.model_id == "glm-5.2"


def test_an_unset_authoring_model_leaves_the_tier_alone(monkeypatch, tmp_path):
    """Absence is not an instruction. Nothing is substituted on a default."""

    monkeypatch.setenv("ZAI_API_KEY", "test-zai-key")
    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", "zai")
    monkeypatch.delenv("LATTICE_AUTHORING_MODEL", raising=False)

    model = router_at(tmp_path).model_for("cad_generation")[1]

    assert model.model_id == "glm-5.2"


def test_an_injected_tier_model_outranks_the_authoring_override(monkeypatch, tmp_path):
    """`Router(models=...)` names the client to use, and this is not the place to overrule it.

    `build_text_model` documents that seam and `production.py` uses it.
    """

    monkeypatch.setenv("ZAI_API_KEY", "test-zai-key")
    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", "zai")
    monkeypatch.setenv("LATTICE_AUTHORING_PROVIDER", "gemini")
    monkeypatch.setenv("LATTICE_AUTHORING_MODEL", "gemini-3.5-flash-lite")

    injected = MockModel()
    router = router_at(tmp_path, models={"mid": injected})

    assert router.model_for("cad_generation")[1] is injected


def test_cad_repair_keeps_its_escalation_rather_than_the_authoring_model(
    monkeypatch, tmp_path
):
    """Repair escalates mid -> mid -> strong, so it must not be pinned to one model.

    A repair that keeps failing is supposed to reach for a stronger model than the one
    that wrote the source.
    """

    monkeypatch.setenv("ZAI_API_KEY", "test-zai-key")
    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", "zai")
    monkeypatch.setenv("LATTICE_AUTHORING_PROVIDER", "gemini")
    monkeypatch.setenv("LATTICE_AUTHORING_MODEL", "gemini-3.5-flash-lite")

    router = router_at(tmp_path)

    assert router.model_for("cad_repair", attempt=0)[1].model_id == "glm-5.2"
    assert router.model_for("cad_repair", attempt=2)[1].model_id == "glm-5.2"
