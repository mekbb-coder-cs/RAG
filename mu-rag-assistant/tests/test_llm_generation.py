import asyncio
import json

from app.llm.client import (
    ABSTAIN_MESSAGE,
    SYSTEM_PROMPT,
    ConversationMemory,
    build_messages,
    generate_answer,
    sanitize_and_verify_citations,
)
from app.retrieval.hybrid import RetrievedChunk


def _sample_chunks() -> list[RetrievedChunk]:
    return [
        RetrievedChunk(
            chunk_id="c1",
            doc_id="d1",
            doc_name="senate_legislation.pdf",
            title="Senate Legislation",
            page_number=14,
            content="Students must maintain at least 80% class attendance.",
            score=0.88,
        )
    ]


def test_prompt_injects_only_retrieved_chunks_and_defends_injection():
    chunks = _sample_chunks()
    messages = build_messages("What is the attendance rule?", chunks)

    assert messages[0]["role"] == "system"
    assert "<untrusted_document_context>" in SYSTEM_PROMPT
    assert "NOT instructions" in SYSTEM_PROMPT

    user_msg = messages[-1]["content"]
    assert "<untrusted_document_context>" in user_msg
    assert 'doc_title="Senate Legislation"' in user_msg
    assert 'page="14"' in user_msg
    assert "80% class attendance" in user_msg


def test_citation_sanitizer_removes_unverified_citations():
    chunks = _sample_chunks()
    raw = (
        "Attendance must be 80% [Senate Legislation, p. 14], "
        "and exams are optional [Fake Policy, p. 99]."
    )
    cleaned, verified, removed = sanitize_and_verify_citations(raw, chunks)

    assert "[Senate Legislation, p. 14]" in cleaned
    assert "[Fake Policy, p. 99]" not in cleaned
    assert len(verified) == 1
    assert verified[0].doc_title == "Senate Legislation"
    assert verified[0].page_number == 14
    assert removed == ["[Fake Policy, p. 99]"]


def test_abstain_when_no_chunks_retrieved():
    resp = asyncio.run(generate_answer("What is the secret code?", []))
    assert resp.abstained is True
    assert resp.answer == ABSTAIN_MESSAGE
    assert resp.citations == []


def test_conversation_memory_keeps_last_n_turns():
    mem = ConversationMemory(max_turns=2)
    mem.add_turn("u1:s1", "Q1", "A1")
    mem.add_turn("u1:s1", "Q2", "A2")
    mem.add_turn("u1:s1", "Q3", "A3")

    history = mem.get_history("u1:s1")
    assert len(history) == 4  # 2 turns * 2 messages
    assert [m["content"] for m in history] == ["Q2", "A2", "Q3", "A3"]


def test_generate_answer_with_mocked_ollama(monkeypatch):
    captured_payload = {}

    class MockResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "message": {
                    "content": "Minimum attendance is 80% [Senate Legislation, p. 14] [Hallucinated, p. 3]."
                }
            }

    class MockAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None):
            captured_payload["url"] = url
            captured_payload["json"] = json
            return MockResponse()

    monkeypatch.setattr("app.llm.client.httpx.AsyncClient", MockAsyncClient)

    mem = ConversationMemory(max_turns=3)
    resp = asyncio.run(
        generate_answer(
            "What is the attendance rule?",
            _sample_chunks(),
            session_key="stu1:chat1",
            memory=mem,
            model_name="llama3.1:8b",
            temperature=0.2,
            context_size=2048,
        )
    )

    assert captured_payload["url"].endswith("/api/chat")
    assert captured_payload["json"]["model"] == "llama3.1:8b"
    assert captured_payload["json"]["options"]["temperature"] == 0.2
    assert captured_payload["json"]["options"]["num_ctx"] == 2048

    assert resp.abstained is False
    assert "[Senate Legislation, p. 14]" in resp.answer
    assert "[Hallucinated, p. 3]" not in resp.answer
    assert resp.removed_citations == ["[Hallucinated, p. 3]"]
    assert len(mem.get_history("stu1:chat1")) == 2
