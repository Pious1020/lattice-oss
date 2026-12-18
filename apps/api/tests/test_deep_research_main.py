"""Production composition checks for the additive research-v1 service."""

from __future__ import annotations

from api import main
from api.deep_research_backend import LazyProductionDeepResearchBackend


def test_main_composes_inert_restartable_production_backend() -> None:
    default = main._DEFAULT_DEEP_RESEARCH_BACKEND

    assert isinstance(default, LazyProductionDeepResearchBackend)
    assert main.DEEP_RESEARCH_TRANSPORT._backend is default
    assert main._DEEP_RESEARCH_RUNTIME_ROOT.is_absolute()


def test_service_injection_can_disable_and_restore_production_default() -> None:
    default = main._DEFAULT_DEEP_RESEARCH_BACKEND

    main.configure_deep_research_service(backend=None)
    try:
        assert main.DEEP_RESEARCH_TRANSPORT._backend is None
    finally:
        main.configure_deep_research_service()

    assert main.DEEP_RESEARCH_TRANSPORT._backend is default
