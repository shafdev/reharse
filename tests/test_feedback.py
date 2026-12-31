import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest
from pydantic import ValidationError

from app import db, feedback
from app.api import conversations
from app.api.supabase_auth import require_account_owner
from app.feedback import RUBRICS, display_report, evaluation_request, verified_report
from app.interviews import InterviewType
from app.main import app
from app.providers.llm.openai import OpenAILLMProvider

TOPIC = InterviewType.PROJECT


def model_output(messages, topic=TOPIC):
    answers = [row for row in messages if row["role"] == "user"]
    ratings = []
    for index, name in enumerate(RUBRICS[topic]):
        answer = answers[index % len(answers)]
        ratings.append({
            "criterion": name, "score": [4, 2, 3, 3][index], "answer_id": answer["id"],
            "quote": answer["content"][:64], "reason": "You gave a concrete example.",
            "suggestion": "Name one alternative you considered and why you rejected it.",
        })
    return {
        "substantive_answer_ids": [a["id"] for a in answers],
        "ratings": ratings, "rewrite_answer_id": ratings[1]["answer_id"],
        "rewrite": "I tested the queue with [number of requests].",
    }


def entry(i, role, content):
    return {"id": i, "role": role, "content": content}


@pytest.mark.parametrize("topic", list(InterviewType))
def test_report_verifies_candidate_evidence_and_coverage(topic):
    transcript = [entry(1, "assistant", "Describe your project."),
                  entry(2, "user", "I implemented the job queue."),
                  entry(3, "assistant", "Why?"), entry(4, "user", "It kept the API responsive."),
                  entry(5, "assistant", "Any other issues?")]
    request = evaluation_request(topic, transcript)
    assert "Any other issues?" not in str(request)
    assert all(name in request[0]["content"] for name in RUBRICS[topic])
    data = model_output(transcript, topic)
    report = verified_report(topic, transcript, json.dumps(data), "demo")
    assert report["average"] == 3 and report["assessed"] == 4
    assert report["last_message_id"] == 5
    data["ratings"][1].update(answer_id=1, quote="Describe your project.")
    data["ratings"][2].update(quote="Invented evidence")
    checked = verified_report(topic, transcript, json.dumps(data), "demo")
    assert checked["assessed"] == 2 and checked["average"] is None
    # The same answer still has another verified citation.
    assert checked["rewrite"]["answer_id"] == 4
    data["ratings"][3].update(quote="More invented evidence")
    assert verified_report(topic, transcript, json.dumps(data), "demo")["rewrite"] is None
    assert checked["ratings"][1]["score"] is None and not checked["ratings"][2]["quote"]
    data["ratings"][0]["score"] = 5
    with pytest.raises(ValidationError):
        verified_report(topic, transcript, json.dumps(data), "demo")


def test_short_and_empty_transcripts():
    messages = [entry(1, "assistant", "Why?")]
    assert verified_report(TOPIC, messages, None, None)["answer_count"] == 0
    messages.append(entry(2, "user", "I built a queue."))
    data = model_output(messages)
    assert verified_report(TOPIC, messages, json.dumps(data), "demo")["average"] is None
    data["ratings"][0]["criterion"] = "Unsupported rating"
    with pytest.raises(ValueError):
        verified_report(TOPIC, messages, json.dumps(data), "demo")


def test_saved_scores_use_the_assessed_points_only(monkeypatch):
    # Reopening a legacy report should work without a model request or a database write.
    saved = {
        "interview_type": TOPIC, "overall_eligible": True, "show_overall": False,
        "ratings": [{"criterion": name, "score": value}
                    for name, value in zip(RUBRICS[TOPIC], (3, 2, 2, 2), strict=True)],
    }
    settings = SimpleNamespace(show_overall_feedback_score=True)
    monkeypatch.setattr(feedback, "get_settings", lambda: settings)
    report = display_report(saved)
    assert (report["points"], report["possible_points"], report["percentage"]) == (9, 16, 56)
    assert all(len(row["levels"]) == 4 for row in report["ratings"])
    assert "percentage" not in saved and "levels" not in saved["ratings"][0]
    saved["ratings"][3]["score"] = None
    assert display_report(saved)["percentage"] == 58
    saved["ratings"][2]["score"] = None
    assert display_report(saved)["percentage"] is None
    saved["ratings"][2]["score"] = 4
    saved["overall_eligible"] = False
    assert display_report(saved)["percentage"] is None
    saved["overall_eligible"] = True
    settings.show_overall_feedback_score = False
    assert display_report(saved)["percentage"] is None


def test_rewrite_must_match_the_feedback_on_the_cited_answer():
    messages = [entry(1, "assistant", "Tell me about a project."),
                entry(2, "user", "I added the first retry queue."),
                entry(3, "assistant", "Why?"), entry(4, "user", "It isolated failures.")]
    payload = model_output(messages)
    payload["rewrite_criterion"] = payload["ratings"][0]["criterion"]
    report = verified_report(TOPIC, messages, json.dumps(payload), "model")
    assert report["rewrite"] is None
    payload["rewrite_criterion"] = payload["ratings"][1]["criterion"]
    report = verified_report(TOPIC, messages, json.dumps(payload), "model")
    assert report["rewrite"]["criterion"] == payload["ratings"][1]["criterion"]


async def test_evaluator_is_one_structured_request_without_automatic_retries():
    provider = object.__new__(OpenAILLMProvider)
    provider.model = "configured-model"
    result = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))])
    create = AsyncMock(return_value=result)
    client = Mock()
    client.with_options.return_value.chat.completions.create = create
    provider.client = client
    request = evaluation_request(TOPIC, [entry(1, "user", "I wrote the API.")])
    assert await provider.review_interview(request) == "{}"
    client.with_options.assert_called_once_with(max_retries=0, timeout=75)
    create.assert_awaited_once_with(
        model="configured-model", messages=request,
        response_format={"type": "json_object"}, temperature=0,
    )


@pytest.mark.integration
@pytest.mark.skipif(
    not os.getenv("MATERIALS_TEST_DSN"), reason="Requires a test PostgreSQL database",
)
async def test_review_lifecycle(monkeypatch):
    # Use a new schema on an explicitly selected test database.
    dsn = os.environ["MATERIALS_TEST_DSN"]
    schema = "feedback_test_" + uuid4().hex
    connection = await asyncpg.connect(dsn)
    try:
        await connection.execute("CREATE SCHEMA " + schema)
        try:
            async with asyncpg.create_pool(dsn, min_size=1, max_size=4,
                                           server_settings={"search_path": schema}) as pool:
                monkeypatch.setattr(db, "_pool", pool)
                await pool.execute(db.SCHEMA_PATH.read_text())
                await pool.execute(db.SCHEMA_PATH.read_text())
                app.dependency_overrides[require_account_owner] = lambda: "owner"
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                            base_url="http://localhost") as client:
                    await exercise_review(client, pool, monkeypatch)
        finally:
            app.dependency_overrides.pop(require_account_owner, None)
            await connection.execute("DROP SCHEMA " + schema + " CASCADE")

    finally:
        await connection.close()


async def exercise_review(client, pool, monkeypatch):
    async def create():
        res = await client.post("/api/conversations", json={"interview_type": TOPIC})
        return "/api/conversations/" + res.json()["id"]

    path = await create()
    # A recent edit to an older interview must not move it above a newer one.
    newer = await create()
    assert (await client.patch(path, json={"title": "Renamed interview"})).status_code == 200
    history = await client.get("/api/conversations")
    assert [item["id"] for item in history.json()] == [newer.split("/")[-1], path.split("/")[-1]]

    headers = {"X-OpenAI-API-Key": "test-only"}
    assert (await client.post(path + "/feedback", headers=headers)).status_code == 409
    app.dependency_overrides[require_account_owner] = lambda: "other"
    assert (await client.post(path + "/finish", json={})).status_code == 404
    app.dependency_overrides[require_account_owner] = lambda: "owner"
    payload = {"answer": "I built a background job queue."}
    responses = await asyncio.gather(*[
        client.post(path + "/finish", json=payload) for _ in range(2)
    ])
    for response in responses:
        assert response.status_code == 200, response.text
        transcript = response.json()["messages"]
        assert len(transcript) == 2 and transcript[-1]["content"] == payload["answer"]
    assert (await client.post(path + "/messages", headers=headers,
                              json={"content": "Too late"})).status_code == 409
    assert await db.add_turn(path.split("/")[-1], "owner", "After", "Late") is None

    calls = []
    entered, release = asyncio.Event(), asyncio.Event()

    class Evaluator:
        def __init__(self, **kwargs):
            pass

        async def aclose(self):
            pass

        async def review_interview(self, request):
            calls.append(request)
            if len(calls) == 1:
                return "invalid"
            entered.set()
            await release.wait()
            return json.dumps(model_output(transcript))

    monkeypatch.setattr(conversations, "OpenAILLMProvider", Evaluator)

    async def review():
        return await client.post(path + "/feedback", headers=headers)

    assert (await review()).status_code == 502
    assert not (await client.get(path)).json()["reviewing"]
    job = asyncio.create_task(review())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert (await review()).status_code == 409
        assert (await client.get(path)).json()["reviewing"]
    finally:
        release.set()
    response = await job
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["answer_count"] == 1 and report["last_message_id"] == transcript[-1]["id"]
    assert report["rewrite"]["answer_id"] == transcript[-1]["id"]
    assert (await client.get(path)).json()["feedback"] == report
    assert (await client.post(path + "/feedback")).json() == report
    assert len(calls) == 2 and calls[0] == calls[1]
    app.dependency_overrides[require_account_owner] = lambda: "other"
    assert (await client.get(path)).status_code == 404
    assert (await review()).status_code == 404
    app.dependency_overrides[require_account_owner] = lambda: "owner"
    empty = await create()
    await client.post(empty + "/finish", json={})
    assert (await client.post(empty + "/feedback")).json()["answer_count"] == 0
    assert len(calls) == 2
    # A crashed request leaves a time-limited lease. Only its successor may save.
    abandoned = await create()
    await client.post(abandoned + "/finish", json=payload)
    cid = UUID(abandoned.split("/")[-1])
    old = await db.claim_review(cid, "owner")
    assert old
    await pool.execute(
        "UPDATE conversations SET feedback_started_at = now() - interval '5 min' WHERE id = $1",
        cid,
    )
    new = await db.claim_review(cid, "owner")
    assert new and not await db.complete_review(cid, "owner", old, report)
    assert await db.complete_review(cid, "owner", new, report)
