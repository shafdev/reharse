import logging
from contextlib import aclosing
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, StringConstraints

from .. import db, materials
from ..interviews import InterviewType
from ..materials import MAX_FILES, Material
from ..providers.llm.openai import OpenAILLMProvider, model_error
from ..turns import build_turn
from .browser_session import resolve_model_credentials
from .supabase_auth import require_account_owner
from .ws_test import SYSTEM_PROMPT

logger = logging.getLogger(__name__)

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
    model_key, endpoint, model = await resolve_model_credentials(
        owner, credential_id, supplied_key, base_url,
    )
    conversation = await db.get_conversation(str(conversation_id), user_id=owner)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    llm_messages = await build_turn(conversation, owner, payload.content, SYSTEM_PROMPT)
    try:
        async with aclosing(
            OpenAILLMProvider(api_key=model_key, base_url=endpoint, model=model)
        ) as llm:
            assistant_text = "".join([token async for token in llm.stream_chat(llm_messages)])
    except Exception as exc:
        logger.warning("LLM chat request failed (%s)", type(exc).__name__)
        status, message = model_error(exc)
        raise HTTPException(status, message) from None
    if not assistant_text.strip():
        raise HTTPException(502, "The model returned an empty reply. Try again.")
    messages = await db.add_turn(str(conversation_id), owner, payload.content, assistant_text)
    if messages is None:
        raise HTTPException(404, "Conversation not found")

    return {
        "conversation": await db.get_conversation(str(conversation_id), user_id=owner),
        "messages": messages,
    }
