import asyncio
import logging
from contextlib import aclosing
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, StringConstraints

from .. import db, materials
from ..feedback import display_report, evaluation_request, verified_report
from ..interview_log import InterviewLog
from ..interviews import InterviewType
from ..materials import MAX_FILES, Material
from ..providers.llm.openai import OpenAILLMProvider, model_error
from ..turns import build_turn
from .browser_session import resolve_model_credentials
from .supabase_auth import require_account_owner
from .ws_test import SYSTEM_PROMPT

router = APIRouter(prefix="/api/conversations", tags=["conversations"])
AccountOwner = Annotated[str, Depends(require_account_owner)]


class ConversationCreate(BaseModel):
    title: str = "New conversation"
    interview_type: InterviewType | None = None
    materials: list[Material] = Field(default_factory=list, max_length=MAX_FILES)


class ConversationUpdate(BaseModel):
    title: str | None = None
    archived: bool | None = None


class ChatMessageCreate(BaseModel):
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


@router.get("")
async def list_conversations(owner: AccountOwner) -> list[dict]:
    return await db.list_conversations(user_id=owner)


@router.post("")
async def create_conversation(payload: ConversationCreate, owner: AccountOwner) -> dict:
    return await db.create_conversation(
        user_id=owner, title=payload.title, interview_type=payload.interview_type,
        materials=[file.model_dump() for file in payload.materials],
    )


@router.get("/{conversation_id}")
async def get_conversation(conversation_id: UUID, owner: AccountOwner) -> dict:
    conversation = await db.get_conversation(str(conversation_id), user_id=owner)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conversation["messages"] = await db.get_messages(str(conversation_id), user_id=owner)
    conversation["materials"] = await materials.list_files(conversation_id, owner)
    if conversation.get("feedback"):
        conversation["feedback"] = display_report(conversation["feedback"])
    return conversation


@router.patch("/{conversation_id}")
async def update_conversation(
    conversation_id: UUID,
    payload: ConversationUpdate,
    owner: AccountOwner,
) -> dict:
    conversation = await db.update_conversation(
        str(conversation_id),
        user_id=owner,
        title=payload.title,
        archived=payload.archived,
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


@router.post("/{conversation_id}/messages")
async def send_chat_message(
    conversation_id: UUID,
    payload: ChatMessageCreate,
    owner: AccountOwner,
    credential_id: Annotated[str | None, Header(alias="X-Rehearse-Credential")] = None,
    supplied_key: Annotated[str | None, Header(alias="X-OpenAI-API-Key")] = None,
    base_url: Annotated[str | None, Header(alias="X-OpenAI-Base-URL")] = None,
) -> dict:
    trace = InterviewLog("text", conversation_id)
    with trace.step("context"):
        model_key, endpoint, model = await resolve_model_credentials(
            owner, credential_id, supplied_key, base_url,
        )
        conversation = await db.get_conversation(str(conversation_id), user_id=owner)
        if conversation is None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        if conversation.get("finished_at"):
            raise HTTPException(409, "This interview has ended.")

        llm_messages = await build_turn(conversation, owner, payload.content, SYSTEM_PROMPT)
    try:
        with trace.step("model"):
            async with aclosing(
                OpenAILLMProvider(api_key=model_key, base_url=endpoint, model=model)
            ) as llm:
                assistant_text = "".join([token async for token in llm.stream_chat(llm_messages)])
    except Exception as exc:
        status, message = model_error(exc)
        raise HTTPException(status, message) from None
    if not assistant_text.strip():
        trace.event("model.empty", level=logging.WARNING)
        raise HTTPException(502, "The model returned an empty reply. Try again.")
    with trace.step("save"):
        messages = await db.add_turn(str(conversation_id), owner, payload.content, assistant_text)
    if messages is None:
        trace.event("save.rejected", level=logging.WARNING)
        raise HTTPException(404, "Conversation not found")

    return {
        "conversation": await db.get_conversation(str(conversation_id), user_id=owner),
        "messages": messages,
    }


class FinishInterview(BaseModel):
    answer: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32000)] = ""


@router.post("/{conversation_id}/finish")
async def finish_interview(
    conversation_id: UUID, payload: FinishInterview, owner: AccountOwner,
) -> dict:
    trace = InterviewLog("finish", conversation_id)
    with trace.step("finish"):
        if not await db.finish_interview(conversation_id, owner, payload.answer):
            raise HTTPException(404, "Interview not found")
        return await get_conversation(conversation_id, owner)


@router.post("/{conversation_id}/feedback")
async def generate_feedback(
    conversation_id: UUID,
    owner: AccountOwner,
    credential_id: Annotated[str | None, Header(alias="X-Rehearse-Credential")] = None,
    supplied_key: Annotated[str | None, Header(alias="X-OpenAI-API-Key")] = None,
    base_url: Annotated[str | None, Header(alias="X-OpenAI-Base-URL")] = None,
) -> dict:
    trace = InterviewLog("feedback", conversation_id)
    with trace.step("review_context"):
        current = await db.get_conversation(str(conversation_id), user_id=owner)
        if not current or not current.get("interview_type"):
            raise HTTPException(404, "Interview not found")
        if not current.get("finished_at"):
            raise HTTPException(409, "End the interview before requesting feedback.")
        if current.get("feedback"):
            trace.event("feedback.cached")
            return display_report(current["feedback"])
        started = await db.claim_review(conversation_id, owner)
    if not started:
        latest = await db.get_conversation(str(conversation_id), user_id=owner)
        if latest and latest.get("feedback"):
            return display_report(latest["feedback"])
        raise HTTPException(409, "Feedback is already in progress. Reopen the interview shortly.")
    try:
        with trace.step("transcript"):
            transcript = await db.get_messages(str(conversation_id), user_id=owner)
        topic = current["interview_type"]
        model, raw = None, None
        if any(message["role"] == "user" for message in transcript):
            with trace.step("review_input"):
                model_key, endpoint, model = await resolve_model_credentials(
                    owner, credential_id, supplied_key, base_url,
                )
                request = evaluation_request(topic, transcript)
            try:
                with trace.step("review"):
                    async with asyncio.timeout(85), aclosing(
                        OpenAILLMProvider(api_key=model_key, base_url=endpoint, model=model)
                    ) as llm:
                        raw = await llm.review_interview(request)
            except Exception as exc:
                status, message = model_error(exc)
                raise HTTPException(status, message) from None
        try:
            with trace.step("verify"):
                report = verified_report(topic, transcript, raw, model)
        except ValueError:
            raise HTTPException(
                502, "The evaluator returned an invalid report. Retry feedback.",
            ) from None
        with trace.step("save_review"):
            if not await db.complete_review(conversation_id, owner, started, report):
                raise HTTPException(
                    409, "This interview changed. Open it again to see the latest report.",
                )
            return display_report(report)
    except (Exception, asyncio.CancelledError):
        await db.complete_review(conversation_id, owner, started, None)
        raise
