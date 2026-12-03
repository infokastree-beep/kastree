"""Copilot stays inside the request when the OpenAI client cannot be built."""

from __future__ import annotations

import uuid
from datetime import date
from unittest.mock import MagicMock

import pytest

from app.schemas.copilot import REFUSAL_MESSAGE, CopilotIntent, EvidencePack
from app.services.commentary import COMMENTARY_UNAVAILABLE
from app.services.copilot_llm import generate_copilot_answer


def _pack() -> EvidencePack:
    return EvidencePack(
        company_id=uuid.uuid4(),
        company_name="Northwind",
        tb_id=uuid.uuid4(),
        period_end=date(2025, 12, 31),
        currency="EUR",
        intent=CopilotIntent.PERIOD_SUMMARY,
    )


def test_missing_openai_key_returns_commentary_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def reject() -> None:
        raise RuntimeError("OPENAI_API_KEY is missing")

    monkeypatch.setattr("app.services.copilot_llm.OpenAI", reject)

    with caplog.at_level("ERROR"):
        result = generate_copilot_answer(
            question="How did the period go?",
            pack=_pack(),
            sleep=lambda _: None,
        )

    assert result.answer.refused is True
    assert result.answer.refusal_message == COMMENTARY_UNAVAILABLE
    assert result.answer.refusal_message != REFUSAL_MESSAGE
    assert "Copilot LLM unavailable after gpt-4o and gpt-4o-mini" in caplog.text


def test_both_models_failing_shows_commentary_unavailable() -> None:
    client = MagicMock()
    client.chat.completions.create.side_effect = RuntimeError("openai down")

    result = generate_copilot_answer(
        question="How did the period go?",
        pack=_pack(),
        openai_client=client,
        sleep=lambda _: None,
    )

    assert result.answer.refusal_message == COMMENTARY_UNAVAILABLE


def test_evidence_refusal_is_unchanged() -> None:
    pack = _pack()
    pack.refusal_reason = REFUSAL_MESSAGE

    result = generate_copilot_answer(
        question="How did the period go?",
        pack=pack,
        sleep=lambda _: None,
    )

    assert result.answer.refusal_message == REFUSAL_MESSAGE
