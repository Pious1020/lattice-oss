"""Persistent service operations for universal clarification state."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from design_state import Assumption, ClarificationQuestion, StateStore, UserAnswer
from design_state.clarification_workflow import answer_question, blocking_questions


class ClarificationService:
    def __init__(self, state_root: str | Path):
        self.store = StateStore(state_root)

    def inspect(self, *, generation: str | None = None) -> list[ClarificationQuestion]:
        questions = [
            item
            for item in self.store.by_type("clarification_question")
            if isinstance(item, ClarificationQuestion)
        ]
        if generation is not None:
            questions = [
                question
                for question in questions
                if question.question_generation == generation
            ]
        return sorted(questions, key=lambda question: question.id)

    def answer(
        self,
        question_id: str,
        value: Any,
        *,
        generation: str,
        provenance: dict[str, Any],
    ) -> tuple[ClarificationQuestion, UserAnswer, str]:
        question = self.store.load(question_id)
        if not isinstance(question, ClarificationQuestion):
            raise ValueError(f"{question_id!r} is not a clarification question")
        history = [
            item
            for item in self.store.by_type("user_answer")
            if isinstance(item, UserAnswer) and item.question == question_id
        ]
        updated, answer = answer_question(
            question,
            value,
            generation=generation,
            provenance=provenance,
            previous_answers=history,
        )
        if self.store.exists(answer.id):
            existing = self.store.load(answer.id)
            if existing == answer:
                head = self.store.head()
                return updated, answer, head.id if head else generation
            raise ValueError(f"answer revision {answer.id!r} already exists")
        self.store.save_many([updated, answer])
        version = self.store.commit(
            f"Record clarification answer {answer.id}",
            changed=[updated.id, answer.id],
            author={"kind": "human", "name": str(provenance.get("actor", "user"))},
        )
        return updated, answer, version.id

    def reject_assumption(
        self,
        assumption_id: str,
        *,
        generation: str,
        provenance: dict[str, Any],
    ) -> tuple[Assumption, str]:
        item = self.store.load(assumption_id)
        if not isinstance(item, Assumption):
            raise ValueError(f"{assumption_id!r} is not an assumption")
        if item.generation is not None and item.generation != generation:
            raise ValueError("stale assumption decision")
        if item.status == "superseded":
            raise ValueError("superseded assumptions are immutable")
        updated = item.model_copy(
            update={
                "status": "rejected",
                "revision": item.revision + 1,
                "generation": generation,
                "provenance": provenance,
            }
        )
        self.store.save(updated)
        version = self.store.commit(
            f"Reject assumption {item.id}",
            changed=[item.id],
            author={"kind": "human", "name": str(provenance.get("actor", "user"))},
        )
        return updated, version.id

    def resume_status(self, *, generation: str) -> dict[str, Any]:
        questions = self.inspect(generation=generation)
        blockers = blocking_questions(questions, generation=generation)
        return {
            "ready": not blockers,
            "generation": generation,
            "blocking_question_ids": [question.id for question in blockers],
            "answered_question_ids": [
                question.id for question in questions if question.status == "answered"
            ],
        }
