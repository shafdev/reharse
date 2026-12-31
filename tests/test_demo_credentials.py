import asyncio
import json
import logging
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from openai import AuthenticationError

from app import db, materials, model_keys
from app.api import browser_session, conversations, supabase_auth, ws_test
from app.config import Settings
from app.interviews import OPENING_QUESTIONS, InterviewType, interview_prompt
from app.main import app
from app.providers.llm import openai as openai_provider
from app.providers.stt import gcp as speech
from app.providers.tts import gcp as synthesis


@pytest.fixture
def demo(monkeypatch):
    records = {}
    credentials = {}
    settings_for_keys = Settings(_env_file=None, model_key_encryption_key=model_keys.Fernet.generate_key())
    monkeypatch.setattr(model_keys, "get_settings", lambda: settings_for_keys)

    async def save_key(owner, base_url, encrypted_key):
        credential_id = str(uuid4())
        credentials[owner] = {
            "base_url": base_url, "credential_id": credential_id, "encrypted_key": encrypted_key,
        }
        return credential_id

    async def read_key(owner):
        return credentials.get(owner)

    async def remove_key(owner):
        credentials.pop(owner, None)

    monkeypatch.setattr(db, "save_model_credential", save_key)
    monkeypatch.setattr(db, "get_model_credential", read_key)
    monkeypatch.setattr(db, "delete_model_credential", remove_key)

    keys = []
    closed = []
    connections = []
    accounts = {name: str(uuid4()) for name in ("reviewer-one", "reviewer-two", "anonymous")}

    settings = supabase_auth.get_settings().model_copy(update={
        "supabase_url": "https://project.supabase.co",
        "supabase_publishable_key": "sb_publishable_test",
    })
    monkeypatch.setattr(supabase_auth, "get_settings", lambda: settings)

    async def auth_user(url, *, headers):
        assert url == "https://project.supabase.co/auth/v1/user"
        assert headers["apikey"] == "sb_publishable_test"
        token = headers["Authorization"].removeprefix("Bearer ")
        if token not in accounts:
            return httpx.Response(401, json={})
        return httpx.Response(
            200, json={"id": accounts[token], "is_anonymous": token == "anonymous"},
        )

    monkeypatch.setattr(app.state, "auth_http", SimpleNamespace(get=auth_user), raising=False)

    async def create_conversation(
        user_id, title="New conversation", *, interview_type=None, materials=None,
    ):
        record = {"id": str(uuid4()), "user_id": user_id, "title": title, "messages": []}
        if interview_type:
            record["title"] = record["interview_type"] = interview_type
            record["messages"].append({
                "role": "assistant", "content": OPENING_QUESTIONS[interview_type],
            })
        records[record["id"]] = record
        return record.copy()

    async def get_conversation(conversation_id, user_id):
        record = records.get(conversation_id)
        if record and record["user_id"] == user_id:
            return record.copy()
        return None

    async def list_conversations(user_id):
        return [record for record in records.values() if record["user_id"] == user_id]

    async def update_conversation(conversation_id, *, user_id, title, archived):
        record = records.get(conversation_id)
        if not record or record["user_id"] != user_id:
            return None
        if title is not None:
            record["title"] = title
        if archived is not None:
            record["archived"] = archived
        return record.copy()

    async def get_messages(conversation_id, *, user_id):
        assert records[conversation_id]["user_id"] == user_id
        return records[conversation_id]["messages"].copy()

    async def add_turn(conversation_id, user_id, user_text, assistant_text):
        assert records[conversation_id]["user_id"] == user_id
        messages = [
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": assistant_text},
        ]
        records[conversation_id]["messages"].extend(messages)
        return messages

    class Model:
        def __init__(self, api_key, *, base_url, model):
            self.api_key = api_key
            keys.append(api_key)
            connections.append((base_url, model))

        async def stream_chat(self, context):
            if context[-1]["content"] == "My project":
                assert "Project interview" in context[0]["content"]
                assert context[1]["content"] == OPENING_QUESTIONS[InterviewType.PROJECT]
            if self.api_key == "rejected-demo-key":
                response = httpx.Response(
                    401, request=httpx.Request("POST", "https://model.test/chat/completions")
                )
                raise AuthenticationError(f"Raw provider error for {self.api_key}",
                                          response=response, body=None)
            yield f"Reply to {context[-1]['content']}."

        async def aclose(self):
            closed.append(self.api_key)

    monkeypatch.setattr(db, "create_conversation", create_conversation)
    monkeypatch.setattr(db, "get_conversation", get_conversation)
    monkeypatch.setattr(db, "list_conversations", list_conversations)
    monkeypatch.setattr(db, "update_conversation", update_conversation)

    async def no_files(*args, **kwargs):
        return []

    monkeypatch.setattr(materials, "list_files", no_files)
    monkeypatch.setattr(db, "get_messages", get_messages)
    monkeypatch.setattr(db, "add_turn", add_turn)
    monkeypatch.setattr(conversations, "OpenAILLMProvider", Model)
    monkeypatch.setattr(ws_test, "OpenAILLMProvider", Model)
    return keys, closed, connections


def browser(origin="https://demo.test", *, token="reviewer-one"):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=origin, headers=headers,
    )


async def test_conversation_link_serves_the_app_and_keeps_messages_private(demo):
    async with browser() as owner, browser(token="reviewer-two") as other:
        res = await owner.post("/api/conversations", json={"title": "Private example"})
        path = "/conversations/" + res.json()["id"]
        page = await other.get(path)
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        assert "Private example" not in page.text
        assert (await other.get("/api" + path)).status_code == 404
        assert (await owner.get("/api" + path)).status_code == 200


async def test_text_history_follows_its_account_across_browsers(demo):
    keys, closed, _ = demo
    async with (
        browser() as first, browser() as second, browser(token=None) as signed_out,
        browser(token="reviewer-two") as outsider,
    ):
        assert (await signed_out.get("/api/session")).status_code == 401
        assert (await signed_out.get("/api/auth-config")).json() == {
            "url": "https://project.supabase.co", "publishable_key": "sb_publishable_test",
        }
        session = await first.get("/api/session")
        assert "set-cookie" not in session.headers
        assert session.headers["cache-control"] == "no-store"
        assert "model_host" in session.json()

        created = await first.post("/api/conversations", json={"user_id": "local"})
        conversation = created.json()
        assert conversation["user_id"].startswith("supabase:")
        assert conversation["user_id"].count(":") == 1
        path = f"/api/conversations/{conversation['id']}"
        assert (await outsider.get(f"{path}?user_id={conversation['user_id']}")).status_code == 404
        assert (await outsider.get("/api/conversations")).json() == []
        assert (await outsider.patch(path, json={"archived": True})).status_code == 404
        wrong_owner = await outsider.post(f"{path}/messages", json={"content": "Hi"}, headers={
            "X-OpenAI-API-Key": "valid-demo-key",
        })
        assert wrong_owner.status_code == 404

        assert (await first.post(f"{path}/messages", json={"content": "Hi"})).status_code == 401
        bad = await first.post(f"{path}/messages", json={"content": "Hi"}, headers={
            "X-OpenAI-API-Key": "rejected-demo-key",
        })
        assert bad.status_code == 401
        assert "x-rehearse-login-required" not in bad.headers
        assert "rejected-demo-key" not in bad.text
        assert (await first.get(path)).json()["messages"] == []

        result = await first.post(f"{path}/messages", json={"content": "Hi"}, headers={
            "X-OpenAI-API-Key": "valid-demo-key",
        })
        assert result.status_code == 200
        assert [message["content"] for message in result.json()["messages"]] == [
            "Hi", "Reply to Hi.",
        ]
        assert "valid-demo-key" not in result.text
        assert keys == closed == ["rejected-demo-key", "valid-demo-key"]
        listed = (await second.get("/api/conversations")).json()
        assert [item["id"] for item in listed] == [conversation["id"]]
        saved = (await second.get(path)).json()
        assert saved["messages"] == result.json()["messages"]
        updated = await second.patch(path, json={"title": "Demo conversation"})
        assert updated.status_code == 200
        assert (await first.get(path)).json()["title"] == "Demo conversation"


async def voice_request(
    conversation_id, key=None, origin="https://demo.test", *,
    pause=False, playback_done=False, finish=False, playback_failed=False, delay_disconnect=False,
):
    incoming = [{"type": "websocket.connect"}]
    if key is not None:
        incoming.append({"type": "websocket.receive", "text": json.dumps(key)})
        incoming.append({"type": "websocket.receive", "bytes": b"mock PCM"})
        if finish:
            if pause:
                incoming.append({"type": "websocket.receive", "text": '{"type":"pause"}'})
                incoming.append({"type": "websocket.receive", "bytes": b"mock silence"})
            incoming.append({"type": "websocket.receive", "text": '{"type":"finish"}'})
        if playback_done:
            incoming.extend([
                {"type": "websocket.receive", "text": json.dumps({
                    "type": "tts_playback_done", "failed": playback_failed,
                })},
                {"type": "websocket.receive", "bytes": b"mock PCM"},
            ])
        if pause and not finish:
            incoming.extend([
                {"type": "websocket.receive", "text": '{"type":"pause"}'},
                {"type": "websocket.receive", "bytes": b"mock silence"},
                {"type": "websocket.receive", "text": '{"type":"resume"}'},
                {"type": "websocket.receive", "bytes": b"mock PCM"},
            ])
        incoming.append({"type": "websocket.receive", "bytes": b"mock silence"})
    incoming.append({"type": "websocket.disconnect", "code": 1000})
    incoming = iter(incoming)
    events = []

    async def receive():
        event = next(incoming)
        if delay_disconnect and event["type"] == "websocket.disconnect":
            await asyncio.sleep(0.01)
        return event

    async def send(event):
        events.append(event)

    path = f"/ws/conversations/{conversation_id}/voice"
    await app({
        "type": "websocket", "path": path, "headers": [
            (b"host", b"demo.test"),
            (b"origin", origin.encode()),
        ], "query_string": b"", "root_path": "", "scheme": "wss", "state": {},
        "subprotocols": [], "server": ("demo.test", 443),
        "client": ("client", 1234), "asgi": {"version": "3.0"},
    }, receive, send)
    return events


@pytest.fixture
def mock_voice(monkeypatch):
    settings = ws_test.get_settings().model_copy(update={
        "stt_provider": "gcp", "tts_provider": "gcp",
    })
    monkeypatch.setattr(ws_test, "get_settings", lambda: settings)

    class VAD:
        _silence_threshold = 2
        FRAME_DURATION_S = 0.032
        SPEECH_FRAMES_REQUIRED = 5

        def process_audio(self, chunk):
            return "speech_started" if chunk == b"mock PCM" else "speech_ended"

        def reset(self):
            pass

    class Speech:
        name = "Mock Google Speech-to-Text"

        def new_session(self):
            return self

        def start(self):
            self.stopped = False
            self.sent_first = False

        def stop(self):
            self.stopped = True

        def feed(self, chunk):
            pass

        def poll(self):
            if self.stopped:
                return [{"is_final": True, "text": "message"}, None]
            if not self.sent_first:
                self.sent_first = True
                return [
                    {"is_final": True, "text": "Spoken"},
                    {"is_final": False, "text": "mess"},
                    {"is_final": False, "text": "message"},
                ]
            return []

        async def aclose(self):
            pass

    class Synthesis:
        name = "Mock Google Text-to-Speech"

        async def synthesize(self, text):
            return b"mock MP3"

        async def aclose(self):
            pass

    monkeypatch.setattr(ws_test, "VoiceActivityDetector", VAD)
    monkeypatch.setattr(speech, "GCPSTTProvider", Speech)
    monkeypatch.setattr(synthesis, "GCPTTSProvider", Synthesis)

    return Synthesis


async def test_turn_logs_are_searchable_and_exclude_content(demo, mock_voice, caplog):
    caplog.set_level(logging.INFO, logger="app.interview")
    async with browser() as client:
        created = await client.post("/api/conversations", json={})
        cid = created.json()["id"]
        auth = {"type": "model_key", "key": "private-key", "access_token": "reviewer-one"}
        await voice_request(cid, auth)
        await client.post(
            f"/api/conversations/{cid}/messages", json={"content": "private answer"},
            headers={"X-OpenAI-API-Key": "private-key"},
        )

    rows = [r.getMessage() for r in caplog.records if r.name == "app.interview"]
    voice = [row for row in rows if "mode=voice" in row]
    assert all(f"interview={cid} " in row for row in rows)
    assert len({row.split("trace=")[1].split()[0] for row in voice}) == 1
    events = [row.split("event=")[1].split()[0] for row in voice if "turn=1 " in row]
    assert events == [
        "stt.started", "speech.ended", "stt.completed", "context.started", "context.completed",
        "model.started", "model.first_token", "model.completed", "save.started", "save.completed",
        "speech_output.started", "speech_output.sent", "playback.waiting",
        "socket.disconnected", "connection.closed",
    ]
    assert any("mode=text" in row and "event=save.completed duration_ms=" in row for row in rows)
    for private in ("private-key", "reviewer-one", "Spoken message", "private answer", "Reply to"):
        assert private not in caplog.text


async def test_voice_recognition_and_model_failures_keep_the_turn_id(
    demo, mock_voice, monkeypatch, caplog,
):
    caplog.set_level(logging.INFO, logger="app.interview")
    auth = {"type": "model_key", "key": "rejected-demo-key", "access_token": "reviewer-one"}
    async with browser() as client:
        created = await client.post("/api/conversations", json={})
        cid = created.json()["id"]
        await voice_request(cid, auth)
        assert "turn=1 event=model.failed" in caplog.text
        assert "error=AuthenticationError" in caplog.text
        assert "rejected-demo-key" not in caplog.text
        monkeypatch.setattr(
            speech.GCPSTTProvider, "poll",
            lambda self: [{"error": "Try again.", "error_type": "PermissionDenied"}],
        )
        await voice_request(cid, auth)
        assert "turn=1 event=stt.failed error=PermissionDenied" in caplog.text


async def test_voice_errors_hide_provider_details_and_keep_the_stage(
    demo, mock_voice, monkeypatch, caplog,
):
    caplog.set_level(logging.INFO, logger="app.interview")
    auth = {"type": "model_key", "key": "private-key", "access_token": "reviewer-one"}

    async def broken_audio(self, text):
        raise RuntimeError("secret provider details")

    async def broken_save(*args):
        raise OSError("private SQL details")

    async with browser() as client:
        response = await client.post(
            "/api/conversations", json={"interview_type": InterviewType.PROJECT},
        )
        cid = response.json()["id"]
        monkeypatch.setattr(mock_voice, "synthesize", broken_audio)
        await voice_request(
            cid, {**auth, "speak_opening": True}, playback_done=True, playback_failed=True,
        )
        assert "event=tts.failed" in caplog.text and "error=RuntimeError" in caplog.text
        assert "event=playback.failed" in caplog.text
        monkeypatch.setattr(db, "add_turn", broken_save)
        events = await voice_request(cid, auth)
        assert events[-1]["code"] == 1011
        assert "event=save.failed" in caplog.text and "error=OSError" in caplog.text
        for private in ("secret provider details", "private SQL details", "private-key"):
            assert private not in caplog.text
            assert private not in str(events)


@pytest.mark.parametrize("delay_disconnect", [True, False])
async def test_playback_warns_only_while_connected(
    demo, mock_voice, monkeypatch, caplog, delay_disconnect,
):
    monkeypatch.setattr(ws_test, "PLAYBACK_WARNING_SECONDS", 0)
    auth = {"type": "model_key", "key": "test-key", "access_token": "reviewer-one"}
    async with browser() as client:
        created = await client.post("/api/conversations", json={})
        cid = created.json()["id"]
        await voice_request(cid, auth, delay_disconnect=delay_disconnect)
    await asyncio.sleep(0.01)
    assert caplog.text.count("event=playback.slow") == int(delay_disconnect)


async def test_slow_stage_warns_once_before_returning(monkeypatch, caplog):
    from app import interview_log

    monkeypatch.setattr(interview_log, "SLOW_SECONDS", 0)
    trace = interview_log.InterviewLog("voice", "bad-path\\nsecret")
    with trace.step("model"):
        await asyncio.sleep(0.01)
        assert "event=model.slow" in caplog.text
    with trace.step("save"):
        pass
    await asyncio.sleep(0.01)
    assert caplog.text.count("event=model.slow") == 1
    assert "save.slow" not in caplog.text and "secret" not in caplog.text


async def test_voice_and_text_take_fresh_material_snapshots(demo, mock_voice, monkeypatch):
    requests = []
    rows = [{"name": "project.md", "status": "processing", "body": None}]

    async def snapshot(cid, owner, *, context):
        assert context
        return rows

    async def capture(self, messages):
        requests.append(messages)
        yield "What trade-offs did you consider?"

    monkeypatch.setattr(materials, "list_files", snapshot)
    monkeypatch.setattr(conversations.OpenAILLMProvider, "stream_chat", capture)
    async with browser() as client:
        created = await client.post("/api/conversations", json={"interview_type": InterviewType.PROJECT})
        cid = created.json()["id"]
        path = f"/api/conversations/{cid}/messages"
        headers = {"X-OpenAI-API-Key": "test-key"}
        result = await client.post(path, json={"content": "A queue"}, headers=headers)
        assert result.status_code == 200
        rows[0].update(status="ready", body="Kafka project")
        await voice_request(cid, {
            "type": "model_key", "key": "voice-demo-key", "access_token": "reviewer-one",
            "base_url": "https://api.deepseek.com/",
        })
        assert len(requests) == 2
        assert "Kafka" not in str(requests[0]) and "1 interview" in requests[0][0]["content"]
        assert "Kafka" in requests[1][1]["content"]
        assert (await client.post(path, json={"content": "My answer"}, headers=headers)).status_code == 200
        assert "Kafka" in requests[2][1]["content"]
        assert "Kafka" not in str(await db.get_messages(cid, user_id=created.json()["user_id"]))


async def test_voice_interview_speaks_existing_question_before_listening(demo, mock_voice, monkeypatch):
    auth = {
        "type": "model_key", "key": "voice-demo-key",
        "base_url": "https://api.deepseek.com/", "access_token": "reviewer-one",
    }
    start = {**auth, "speak_opening": True}
    topic = InterviewType.BEHAVIOURAL
    async with browser() as client:
        created = await client.post("/api/conversations", json={"interview_type": topic})
        interview = created.json()
        cid = interview["id"]
        events = await voice_request(cid, start)
        updates = [json.loads(event["text"]) for event in events if "text" in event]
        assert [msg["type"] for msg in updates] == ["config", "tts_chunk_start", "tts_stream_end"]
        assert updates[0]["speak_opening"] is True
        assert updates[1]["text"] == OPENING_QUESTIONS[topic]
        assert [event["bytes"] for event in events if "bytes" in event] == [b"mock MP3"]
        detail = f"/api/conversations/{cid}"
        assert (await client.get(detail)).json()["messages"] == interview["messages"]

        # Reconnecting without the launch flag goes straight to the candidate's answer.
        resumed = await voice_request(cid, auth)
        updates = [json.loads(event["text"]) for event in resumed if "text" in event]
        assert updates[0]["speak_opening"] is False
        assert updates[1]["type"] == "vad"
        assert any(msg["type"] == "transcript" for msg in updates)
        continued = await voice_request(cid, start)
        assert not json.loads(continued[1]["text"])["speak_opening"]

        async def unavailable(self, text):
            raise RuntimeError("TTS unavailable")

        monkeypatch.setattr(mock_voice, "synthesize", unavailable)
        fresh = await client.post("/api/conversations", json={"interview_type": topic})
        events = await voice_request(fresh.json()["id"], start, playback_done=True)
        updates = [json.loads(event["text"]) for event in events if "text" in event]
        assert updates[1]["type"] == "tts_stream_end"
        assert updates[1]["audio_incomplete"] and updates[1]["total_chunks"] == 0
        assert [msg["text"] for msg in updates if msg["type"] == "transcript"] == ["Spoken message"]


async def test_voice_uses_first_message_key_and_checks_origin_and_owner(demo, mock_voice):
    keys, closed, connections = demo
    async with browser() as first:
        conversation = await first.post("/api/conversations", json={})
        conversation_id = conversation.json()["id"]
        credential = {
            "type": "model_key", "key": "voice-demo-key",
            "base_url": "https://api.deepseek.com/", "access_token": "reviewer-one",
        }

        disallowed = await voice_request(conversation_id, credential, "https://other.test")
        assert disallowed[0]["type"] == "websocket.close"
        wrong_owner = await voice_request(conversation_id, {
            **credential, "access_token": "reviewer-two",
        })
        assert wrong_owner[-1]["type"] == "websocket.close"
        unauthenticated = await voice_request(conversation_id, {
            **credential, "access_token": "expired",
        })
        assert unauthenticated[-1]["type"] == "websocket.close"
        assert any("sign_in_required" in event.get("text", "") for event in unauthenticated)
        empty_key = await voice_request(conversation_id, {**credential, "key": ""})
        assert empty_key[-1]["type"] == "websocket.close"
        branded_endpoint = {**credential, "base_url": "https://unlisted.example/v1"}
        unsupported = await voice_request(conversation_id, branded_endpoint)
        assert unsupported[-1]["type"] == "websocket.close"
        assert any("Choose an OpenAI base URL" in event.get("text", "") for event in unsupported)
        assert not keys

        bad = await voice_request(
            conversation_id, {**credential, "key": "rejected-demo-key"},
        )
        assert bad[-1]["type"] == "websocket.close"
        assert "rejected-demo-key" not in str(bad)
        assert (await first.get(f"/api/conversations/{conversation_id}")).json()["messages"] == []

        events = await voice_request(conversation_id, credential)
        assert keys == closed == ["rejected-demo-key", "voice-demo-key"]
        assert connections[-1] == ("https://api.deepseek.com", "deepseek-flash")
        updates = [json.loads(event["text"]) for event in events if "text" in event]
        assert [msg["text"] for msg in updates if msg["type"] == "interim"] == ["Spoken message"]
        assert any(event.get("bytes") == b"mock MP3" for event in events)
        assert "voice-demo-key" not in str(events)
        history = await first.get(f"/api/conversations/{conversation_id}")
        assert [message["content"] for message in history.json()["messages"]] == [
            "Spoken message", "Reply to Spoken message.",
        ]

        paused = await voice_request(conversation_id, credential, pause=True)
        turns = [json.loads(event["text"]) for event in paused if "text" in event]
        assert [event["text"] for event in turns if event["type"] == "transcript"] == [
            "Spoken message Spoken message"
        ]
        assert [event["continuation"] for event in turns if event["type"] == "vad"
                and event["event"] == "speech_started"] == [False, True]
        assert next(event for event in turns if event["type"] == "voice_paused")

        saved = await first.put("/api/model-settings", json={
            "key": "saved-voice-key", "base_url": credential["base_url"],
        })
        saved_auth = {
            "type": "model_key", "access_token": "reviewer-one",
            "credential_id": saved.json()["credential_id"],
        }
        voice = await voice_request(conversation_id, saved_auth)
        assert any(event.get("bytes") == b"mock MP3" for event in voice)
        assert keys[-1] == "saved-voice-key"
        assert "saved-voice-key" not in str(voice)
        await first.delete("/api/model-settings")
        assert (await voice_request(conversation_id, saved_auth))[-1]["type"] == "websocket.close"


async def test_text_routes_to_the_selected_server_approved_endpoint(demo, monkeypatch):
    keys, closed, connections = demo
    settings = browser_session.get_settings().model_copy(update={
        "openai_endpoint_models": {"https://models.example/v1/": "demo-model"},
    })
    monkeypatch.setattr(browser_session, "get_settings", lambda: settings)

    async with browser() as client:
        session = await client.get("/api/session")
        assert session.json()["endpoints"]["https://models.example/v1"] == "demo-model"
        conversation = await client.post("/api/conversations", json={})
        path = f"/api/conversations/{conversation.json()['id']}"

        for url in ("https://unlisted.example/v1", "https://models.example/admin"):
            response = await client.post(f"{path}/messages", json={"content": "Hi"}, headers={
                "X-OpenAI-API-Key": "demo-provider-key", "X-OpenAI-Base-URL": url,
            })
            assert response.status_code == 400
        assert not keys

        response = await client.post(f"{path}/messages", json={"content": "Hi"}, headers={
            "X-OpenAI-API-Key": "demo-provider-key",
            "X-OpenAI-Base-URL": "https://models.example/v1/",
        })
        assert response.status_code == 200
        assert keys == closed == ["demo-provider-key"]
        assert connections == [("https://models.example/v1", "demo-model")]


async def test_external_login_is_required_for_conversation_access(demo):
    async with browser() as reviewer:
        assert (await reviewer.get("/api/session")).status_code == 200
        created = await reviewer.post("/api/conversations", json={})
        path = f"/api/conversations/{created.json()['id']}"
        for token in ("expired", "anonymous", ""):
            async with browser(token=token) as visitor:
                visitor.cookies.set("rehearse_session", "x" * 43)
                response = await visitor.get(path)
                assert response.status_code == 401
                assert response.headers["x-rehearse-login-required"] == "1"

    async with browser("http://demo.test") as insecure:
        assert (await insecure.get("/api/auth-config")).status_code == 403
        assert (await insecure.get("/api/session")).status_code == 403


async def test_auth_config_does_not_expose_a_privileged_key(monkeypatch):
    settings = supabase_auth.get_settings().model_copy(update={
        "supabase_url": "https://project.supabase.co",
        "supabase_publishable_key": "sb_secret_test",
    })
    monkeypatch.setattr(supabase_auth, "get_settings", lambda: settings)
    async with browser(token=None) as client:
        result = await client.get("/api/auth-config")
        assert result.status_code == 503
        assert "sb_secret_test" not in result.text


async def test_openai_client_uses_supplied_connection_and_blocks_redirects(monkeypatch):
    clients = []

    def make_client(**kwargs):
        client = httpx.AsyncClient(**kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(openai_provider, "AsyncClient", make_client)
    provider = openai_provider.OpenAILLMProvider(
        api_key="demo-provider-key", base_url="https://models.example/v1", model="demo-model",
    )
    try:
        assert str(provider.client.base_url) == "https://models.example/v1/"
        assert provider.client.api_key == "demo-provider-key"
        assert provider.model == "demo-model"
        assert len(clients) == 1 and not clients[0].follow_redirects
    finally:
        await provider.aclose()


async def test_saved_model_key_follows_only_its_account(demo):
    keys, _, connections = demo
    url = "https://api.deepseek.com"
    secret = "test-credential-for-account-one"
    async with (
        browser() as first, browser() as reload, browser(token="reviewer-two") as other,
        browser(token=None) as visitor,
    ):
        path = "/api/model-settings"
        payload = {"base_url": url + "/", "key": secret}
        assert (await visitor.put(path, json=payload)).status_code == 401
        assert (await visitor.delete(path)).status_code == 401
        assert (await first.put(path, json={**payload, "key": "bad key"})).status_code == 400
        assert (await first.put(path, json={**payload, "base_url": "https://unlisted.test"})).status_code == 400
        assert not (await first.get("/api/session")).json()["credential_id"]

        saved = await first.put(path, json={**payload, "user_id": "forged"})
        assert saved.status_code == 200 and secret not in saved.text
        session = await reload.get("/api/session")
        assert session.headers["cache-control"] == "no-store"
        assert session.json()["base_url"] == url
        assert session.json()["credential_id"] == saved.json()["credential_id"]
        assert secret not in session.text
        assert not (await other.get("/api/session")).json()["credential_id"]
        headers = {"X-Rehearse-Credential": session.json()["credential_id"]}
        conversation = await reload.post("/api/conversations", json={})
        route = f"/api/conversations/{conversation.json()['id']}/messages"
        assert (await other.post(route, json={"content": "Hi"}, headers=headers)).status_code == 409
        wrong_url = {**headers, "X-OpenAI-Base-URL": "https://api.openai.com/v1"}
        assert (await reload.post(route, json={"content": "Hi"}, headers=wrong_url)).status_code == 400
        assert not keys
        answer = await reload.post(route, json={"content": "Hi"}, headers=headers)
        assert answer.status_code == 200 and secret not in answer.text
        assert keys == [secret] and connections[-1][0] == url

        await other.delete(path)
        replaced = await first.put(path, json={**payload, "key": "replacement-key"})
        assert replaced.json()["credential_id"] != headers["X-Rehearse-Credential"]
        assert (await reload.post(route, json={"content": "Hi"}, headers=headers)).status_code == 409
        assert (await first.delete(path)).status_code == 200
        assert not (await reload.get("/api/session")).json()["credential_id"]
        headers["X-Rehearse-Credential"] = replaced.json()["credential_id"]
        assert (await reload.post(route, json={"content": "Hi"}, headers=headers)).status_code == 409


def test_encrypted_key_survives_restart_and_rejects_substitution(monkeypatch, tmp_path):
    monkeypatch.setattr(model_keys.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("MODEL_KEY_ENCRYPTION_KEY", "")
    monkeypatch.setattr(model_keys, "get_settings", lambda: Settings(_env_file=None))
    encrypted = model_keys.encrypt_model_key("one", "https://example.org", "demo-api-key")
    assert b"demo-api-key" not in encrypted
    assert model_keys.decrypt_model_key("one", "https://example.org", encrypted) == "demo-api-key"
    key_file = tmp_path / ".local/share/rehearse/model-key.fernet"
    assert key_file.stat().st_mode & 0o077 == 0
    for owner, url in [("two", "https://example.org"), ("one", "https://other.org")]:
        with pytest.raises(HTTPException) as exc:
            model_keys.decrypt_model_key(owner, url, encrypted)
        assert exc.value.status_code == 503
    key_file.unlink()
    with pytest.raises(HTTPException):
        model_keys.decrypt_model_key("one", "https://example.org", encrypted)
    assert not key_file.exists()


async def test_new_interview_setup(demo):
    assert interview_prompt({}, "ordinary chat") == "ordinary chat"
    async with browser() as client, browser(token="reviewer-two") as outsider:
        path = "/api/conversations"
        invalid = await client.post(path, json={"interview_type": "other"})
        assert invalid.status_code == 422
        for topic in InterviewType:
            created = await client.post(path, json={"interview_type": topic})
            assert created.status_code == 200
            interview = created.json()
            assert interview["title"] == topic
            assert interview["messages"] == [
                {"role": "assistant", "content": OPENING_QUESTIONS[topic]},
            ]
            detail = f"{path}/{interview['id']}"
            assert (await outsider.get(detail)).status_code == 404
            assert (await client.get(detail)).json()["interview_type"] == topic

        await client.patch(detail, json={"title": "Practice"})
        result = await client.post(
            f"{detail}/messages", json={"content": "My project"},
            headers={"X-OpenAI-API-Key": "demo-key"},
        )
        assert result.status_code == 200


@pytest.mark.parametrize("paused", [False, True])
async def test_finish_during_speech_flushes_last_words_without_a_follow_up(
    demo, mock_voice, paused,
):
    async with browser() as client:
        created = await client.post("/api/conversations", json={"interview_type": InterviewType.PROJECT})
        cid = created.json()["id"]
        auth = {
            "type": "model_key", "key": "valid-demo-key", "access_token": "reviewer-one",
            "base_url": "https://api.openai.com/v1",
        }
        events = await voice_request(cid, auth, finish=True, pause=paused)
        updates = [json.loads(event["text"]) for event in events if "text" in event]
        assert updates[-1]["type"] == "finish_ready"
        assert updates[-1]["text"] == "Spoken message"
        assert not any(row["type"] == "llm_start" for row in updates)
        assert len((await client.get(f"/api/conversations/{cid}")).json()["messages"]) == 1
