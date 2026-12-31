import os
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Security, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from auth.service import get_current_active_user
from core.database import get_db
from core.errors import ServiceUnavailableError
from core.logging import logger
from schemas.models import User
from schemas.rag import DocumentResponse
from services.conversation import get_user_conversation
from services.documents import (
    create_document_record,
    delete_conversation_document,
    enqueue_document_job,
    list_conversation_documents,
    save_uploaded_file_to_staging,
)

documents_router = APIRouter()


@documents_router.post(
    "/conversations/{conversation_id}/documents/upload",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentResponse,
)
async def upload_document(
    request: Request,
    conversation_id: UUID,
    file: UploadFile,
    db: AsyncSession = Depends(get_db),
    current_user: User = Security(get_current_active_user, scopes=["documents:create"]),
):
    await get_user_conversation(db, conversation_id, current_user.id)

    document_id = uuid4()
    staged_path: str | None = None
    try:
        staged_path, file_size, filename, content_type = (
            await save_uploaded_file_to_staging(file, document_id)
        )

        document = await create_document_record(
            db,
            document_id=document_id,
            user_id=current_user.id,
            conversation_id=conversation_id,
            filename=filename,
            content_type=content_type,
            size_bytes=file_size,
        )

        try:
            await enqueue_document_job(
                request.app.state.redis_service,
                document_id=document.id,
                conversation_id=conversation_id,
                user_id=current_user.id,
                filename=document.filename,
                content_type=document.content_type,
                file_path=staged_path,
            )
        except Exception as exc:
            logger.exception("Failed to enqueue indexing job for document %s", document.id)
            document.status = "failed"
            document.error_message = (
                "Failed to queue document for indexing. Please try again."
            )
            await db.commit()
            raise ServiceUnavailableError(
                "Document indexing queue is temporarily unavailable."
            ) from exc

        staged_path = None
        return document
    finally:
        if staged_path and os.path.exists(staged_path):
            os.remove(staged_path)


@documents_router.get(
    "/conversations/{conversation_id}/documents",
    response_model=list[DocumentResponse],
)
async def list_documents(
    conversation_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Security(get_current_active_user, scopes=["documents:read"]),
):
    return await list_conversation_documents(db, current_user.id, conversation_id)


@documents_router.delete(
    "/conversations/{conversation_id}/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_document(
    request: Request,
    conversation_id: UUID,
    document_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Security(get_current_active_user, scopes=["documents:delete"]),
):
    await delete_conversation_document(
        db,
        document_id=document_id,
        conversation_id=conversation_id,
        user_id=current_user.id,
        vector_store=request.app.state.vector_store_service,
    )
