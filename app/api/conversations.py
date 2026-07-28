import logging

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .. import db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/conversations", tags=["conversations"])


class ConversationCreate(BaseModel):
    title: str = "New conversation"
    user_id: str = "local"


class ConversationUpdate(BaseModel):
    title: str | None = None
    archived: bool | None = None


class ChatMessageCreate(BaseModel):
    content: str = Field(min_length=1)
    user_id: str = "local"


@router.get("")
async def list_conversations(user_id: str = Query(default="local")) -> list[dict]:
    return await db.list_conversations(user_id=user_id)


@router.post("")
async def create_conversation(payload: ConversationCreate) -> dict:
    return await db.create_conversation(user_id=payload.user_id, title=payload.title)


@router.get("/{conversation_id}")
async def get_conversation(conversation_id: str, user_id: str = Query(default="local")) -> dict:
    conversation = await db.get_conversation(conversation_id, user_id=user_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conversation["messages"] = await db.get_messages(conversation_id)
    return conversation


@router.patch("/{conversation_id}")
async def update_conversation(
    conversation_id: str,
    payload: ConversationUpdate,
    user_id: str = Query(default="local"),
) -> dict:
    conversation = await db.update_conversation(
        conversation_id,
        user_id=user_id,
        title=payload.title,
        archived=payload.archived,
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


@router.post("/{conversation_id}/messages")
async def send_chat_message(conversation_id: str, payload: ChatMessageCreate) -> dict:
    conversation = await db.get_conversation(conversation_id, user_id=payload.user_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    from ..api.ws_test import SYSTEM_PROMPT
    from ..providers.llm.openai import OpenAILLMProvider

    user_message = await db.add_message(conversation_id, "user", payload.content)
    await db.maybe_set_generated_title(conversation_id, payload.content)

    stored_messages = await db.get_messages(conversation_id)
    llm_messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    llm_messages.extend(
        {"role": message["role"], "content": message["content"]}
        for message in stored_messages
        if message["role"] in {"user", "assistant"}
    )

    llm = OpenAILLMProvider()
    response_parts: list[str] = []
    try:
        async for token in llm.stream_chat(llm_messages):
            response_parts.append(token)
    except Exception as exc:
        logger.exception("LLM chat response failed")
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    assistant_text = "".join(response_parts)
    assistant_message = await db.add_message(conversation_id, "assistant", assistant_text)

    return {
        "conversation": await db.get_conversation(conversation_id, user_id=payload.user_id),
        "messages": [user_message, assistant_message],
    }
