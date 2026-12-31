from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Security, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from auth.service import get_current_active_user
from core.database import get_db
from schemas.models import User
from schemas.schema import ConversationCreate, ConversationResponse, MessageResponse
from services.conversation import (
    create_conversation,
    delete_conversation,
    get_user_conversation,
    list_user_conversations,
)
from services.message import list_messages

conv_router = APIRouter()


@conv_router.get("/conversations", response_model=list[ConversationResponse])
async def list_conversations(
    db: AsyncSession = Depends(get_db),
    current_user: User = Security(
        get_current_active_user, scopes=["conversations:read"]
    ),
    limit: Optional[int] = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    return await list_user_conversations(
        db, current_user.id, limit=limit, offset=offset
    )


@conv_router.get(
    "/conversations/{conversation_id}", response_model=ConversationResponse
)
async def get_conversation(
    conversation_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Security(
        get_current_active_user, scopes=["conversations:read"]
    ),
):
    return await get_user_conversation(db, conversation_id, current_user.id)


@conv_router.get(
    "/conversations/{conversation_id}/messages",
    response_model=list[MessageResponse],
)
async def list_conversation_messages(
    conversation_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Security(
        get_current_active_user, scopes=["conversations:read"]
    ),
    limit: Optional[int] = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    return await list_messages(
        db, conversation_id, current_user.id, limit=limit, offset=offset
    )


@conv_router.post(
    "/conversations",
    status_code=status.HTTP_201_CREATED,
    response_model=ConversationResponse,
)
async def start_conversation(
    body: ConversationCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Security(
        get_current_active_user, scopes=["conversations:create"]
    ),
):
    """Create a new conversation row for the authenticated user."""
    conversation = await create_conversation(
        db, user_id=current_user.id, title=body.title
    )
    return conversation


@conv_router.delete(
    "/conversations/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_conversation_route(
    conversation_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Security(
        get_current_active_user, scopes=["conversations:delete"]
    ),
):
    """Delete a conversation and its messages, documents, and vector chunks."""
    vector_store = getattr(request.app.state, "vector_store_service", None)
    await delete_conversation(
        db,
        conversation_id=conversation_id,
        user_id=current_user.id,
        vector_store=vector_store,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
