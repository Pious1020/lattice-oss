"""Focused tests for the orchestrator-to-recipe-learning seam."""

from __future__ import annotations

import inspect
import unittest
from collections.abc import Callable
from types import SimpleNamespace
from unittest import mock

from agent_orchestrator.controller import DesignRunController


class LearningIntegrationTests(unittest.TestCase):
    """Verify the fail-soft recorder adapter without executing a design run."""

    @staticmethod
    def _controller(
        recipe_id: str | None,
        recorder: Callable[[str, bool, list[str] | None], object] | None,
    ) -> DesignRunController:
        controller = object.__new__(DesignRunController)
        controller._recipe_id = recipe_id
        controller._result_recorder = recorder
        return controller

    def test_missing_recipe_identity_skips_recorder(self) -> None:
        calls: list[tuple[object, ...]] = []
        controller = self._controller(None, lambda *args: calls.append(args))

        controller._record_recipe_result(
            success=False,
            validation_errors=["must not be recorded"],
        )

        self.assertEqual(calls, [])

    def test_failure_forwards_exact_messages_in_order(self) -> None:
        calls: list[tuple[str, bool, list[str] | None]] = []
        controller = self._controller(
            "recipe-enclosure",
            lambda recipe_id, success, errors: calls.append(
                (recipe_id, success, errors)
            ),
        )
        errors = [
            "wall thickness is 1.2 mm; minimum is 1.6 mm",
            "lid/base interference volume is 3.75 mm^3",
        ]

        controller._record_recipe_result(
            success=False,
            validation_errors=errors,
        )

        self.assertEqual(
            calls,
            [("recipe-enclosure", False, errors)],
        )

    def test_success_forwards_empty_error_list(self) -> None:
        calls: list[tuple[str, bool, list[str] | None]] = []
        controller = self._controller(
            "recipe-adapter",
            lambda recipe_id, success, errors: calls.append(
                (recipe_id, success, errors)
            ),
        )

        controller._record_recipe_result(success=True, validation_errors=[])

        self.assertEqual(calls, [("recipe-adapter", True, [])])

    def test_recorder_exception_is_swallowed(self) -> None:
        def raising_recorder(
            _recipe_id: str,
            _success: bool,
            _errors: list[str] | None,
        ) -> None:
            raise RuntimeError("recipe store unavailable")

        controller = self._controller("recipe-enclosure", raising_recorder)

        result = controller._record_recipe_result(
            success=False,
            validation_errors=["exact validation failure"],
        )

        self.assertIsNone(result)

    def test_missing_injected_recorder_uses_production_learning_writer(self) -> None:
        controller = self._controller("recipe-enclosure", None)

        with mock.patch(
            "recipe_library.learning.record_run_result"
        ) as production_recorder:
            controller._record_recipe_result(
                success=False,
                validation_errors=["exact validation failure"],
            )

        production_recorder.assert_called_once_with(
            "recipe-enclosure",
            False,
            ["exact validation failure"],
        )

    def test_production_writer_uses_terminal_generation_as_event_id(self) -> None:
        controller = self._controller("recipe-enclosure", None)
        controller.run = SimpleNamespace(id="run-001", final_version="gen-009")

        with mock.patch(
            "recipe_library.learning.record_run_result"
        ) as production_recorder:
            controller._record_recipe_result(
                success=True,
                validation_errors=[],
            )

        production_recorder.assert_called_once_with(
            "recipe-enclosure",
            True,
            [],
            event_id="run-001:gen-009",
        )

    def test_constructor_learning_arguments_default_to_none(self) -> None:
        parameters = inspect.signature(DesignRunController.__init__).parameters
        resume_parameters = inspect.signature(
            DesignRunController.resume_from_checkpoint
        ).parameters

        self.assertIsNone(parameters["recipe_id"].default)
        self.assertIsNone(parameters["result_recorder"].default)
        self.assertIsNone(resume_parameters["recipe_id"].default)
        self.assertIsNone(resume_parameters["result_recorder"].default)


if __name__ == "__main__":
    unittest.main()
