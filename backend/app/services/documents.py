from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from typing import Optional
from uuid import UUID, uuid4

import aiofiles
import fitz
from fastapi import UploadFile
from fastapi.concurrency import run_in_threadpool
from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
import tiktoken

from core.config import getSettings
from core.database import SessionLocal
from core.errors import BadRequest, NotFoundError, UserBaseException, ValidationError
from core.logging import logger
from schemas.models import Document, DocumentParentChunk
from services.conversation import get_user_conversation
from services.embeddings import EmbeddingService
from services.memory import RedisMemoryService
from services.vector_store import VectorChunk, VectorStoreService

ALLOWED_EXTENSION_TO_MIME = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
}
ALLOWED_CONTENT_TYPES = set(ALLOWED_EXTENSION_TO_MIME.values())
ALLOWED_EXTENSIONS = set(ALLOWED_EXTENSION_TO_MIME.keys())


@dataclass
class ExtractedPage:
    text: str
    page_number: Optional[int]


@dataclass
class ExtractedChunk:
    text: str
    parent_id: str
    parent_text: str
    page_number: Optional[int]


def _file_extension(filename: str) -> str:
    return f".{filename.rsplit('.', 1)[-1].lower()}" if "." in filename else ""


def _normalize_content_type(content_type: Optional[str]) -> str:
    if not content_type:
        return ""
    return content_type.split(";", 1)[0].strip().lower()


def _sanitize_filename(filename: Optional[str]) -> str:
    cleaned = os.path.basename((filename or "").strip())
    return (cleaned[:255] if cleaned else "document")


def _safe_document_error(exc: Exception) -> str:
    """Return a sanitized error message safe for database storage and API responses."""
    if isinstance(exc, UserBaseException):
        return str(exc.detail)[:500]
    if isinstance(exc, (fitz.FileDataError, UnicodeDecodeError)):
        return "Could not parse the uploaded file. Please upload a valid PDF or UTF-8 text file."
    return "Document indexing failed due to an internal error. Please try again later."


def _staging_file_path(document_id: UUID, filename: str) -> str:
    settings = getSettings()
    os.makedirs(settings.DOCUMENT_STAGING_DIR, exist_ok=True)
    ext = _file_extension(filename)
    return os.path.join(settings.DOCUMENT_STAGING_DIR, f"{document_id}{ext}")


def _validate_file_magic_and_content(content: bytes, extension: str) -> None:
    if extension == ".pdf":
        # PDF spec allows leading whitespace/bytes before %PDF- within first 1024 bytes.
        if b"%PDF-" not in content[:1024]:
            raise ValidationError("File content does not match a valid PDF document")
    elif extension == ".txt":
        if b"\x00" in content:
            raise ValidationError("Text files cannot contain binary null bytes")
        try:
            content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValidationError("Text file must be valid UTF-8 encoded text") from exc


def validate_upload(
    file: UploadFile,
    size_bytes: int,
    *,
    content: Optional[bytes] = None,
) -> tuple[str, str]:
    """Validate upload size, matching extension + MIME type, and optional magic bytes."""
    settings = getSettings()
    filename = _sanitize_filename(file.filename)
    extension = _file_extension(filename)
    content_type = _normalize_content_type(file.content_type)

    if size_bytes <= 0:
        raise ValidationError("Uploaded file is empty")
    if size_bytes > settings.MAX_UPLOAD_BYTES:
        raise ValidationError("Uploaded file is too large")
    if extension not in ALLOWED_EXTENSIONS or content_type not in ALLOWED_CONTENT_TYPES:
        raise ValidationError("Only PDF and TXT files are supported")
    if ALLOWED_EXTENSION_TO_MIME.get(extension) != content_type:
        raise ValidationError(
            "File extension and Content-Type do not match supported PDF or TXT formats"
        )
    if content is not None:
        _validate_file_magic_and_content(content, extension)

    return filename, content_type


async def save_uploaded_file_to_staging(
    file: UploadFile, document_id: UUID
) -> tuple[str, int, str, str]:
    """Validate uploaded file (type, extension, size, magic bytes) and write to staging dir."""
    settings = getSettings()

    file.file.seek(0, os.SEEK_END)
    size = file.file.tell()
    file.file.seek(0)

    if size <= 0:
        raise ValidationError("Uploaded file is empty")
    if size > settings.MAX_UPLOAD_BYTES:
        raise ValidationError("Uploaded file is too large")

    raw_bytes = await file.read()
    filename, content_type = validate_upload(file, len(raw_bytes), content=raw_bytes)
    staged_path = _staging_file_path(document_id, filename)

    try:
        async with aiofiles.open(staged_path, "wb") as buffer:
            await buffer.write(raw_bytes)
    except Exception:
        if os.path.exists(staged_path):
            os.remove(staged_path)
        raise

    return staged_path, len(raw_bytes), filename, content_type


def extract_text_pages(
    *, filename: str, content_type: str, file_path: str
) -> list[ExtractedPage]:
    extension = _file_extension(filename)
    normalized_ct = _normalize_content_type(content_type)

    if extension == ".pdf" and normalized_ct == "application/pdf":
        pages: list[ExtractedPage] = []
        with fitz.open(file_path) as pdf:
            for index, page in enumerate(pdf, start=1):
                text = page.get_text("text").strip()
                if text:
                    pages.append(ExtractedPage(text=text, page_number=index))
        return pages

    if extension == ".txt" and normalized_ct == "text/plain":
        with open(file_path, "r", encoding="utf-8") as f:
            text = f.read().strip()
        return [ExtractedPage(text=text, page_number=None)] if text else []

    raise BadRequest("Only PDF and TXT files are supported")


def get_token_length(text: str) -> int:
    return len(tiktoken.get_encoding("cl100k_base").encode(text))


def split_pages_hierarchical(pages: list[ExtractedPage]) -> list[ExtractedChunk]:
    settings = getSettings()

    parent_splitter = RecursiveCharacterTextSplitter(
        chunk_size=settings.PARENT_CHUNK_SIZE_TOKENS,
        chunk_overlap=settings.PARENT_CHUNK_OVERLAP_TOKENS,
        length_function=get_token_length,
    )

    child_splitter = RecursiveCharacterTextSplitter(
        chunk_size=200,
        chunk_overlap=20,
        length_function=get_token_length,
    )

    chunks = []
    for page in pages:
        parent_texts = parent_splitter.split_text(page.text)

        for p_idx, parent_text in enumerate(parent_texts):
            parent_id = f"page_{page.page_number or 0}_parent_{p_idx}"
            child_texts = child_splitter.split_text(parent_text)

            for child_text in child_texts:
                cleaned = child_text.strip()
                if cleaned:
                    chunks.append(
                        ExtractedChunk(
                            text=cleaned,
                            parent_id=parent_id,
                            parent_text=parent_text,
                            page_number=page.page_number,
                        )
                    )
    return chunks


async def create_document_record(
    db: AsyncSession,
    *,
    document_id: Optional[UUID] = None,
    user_id: UUID,
    conversation_id: UUID,
    filename: str,
    content_type: str,
    size_bytes: int,
) -> Document:
    await get_user_conversation(db, conversation_id, user_id)

    document = Document(
        id=document_id or uuid4(),
        user_id=user_id,
        conversation_id=conversation_id,
        filename=filename,
        content_type=content_type,
        size_bytes=size_bytes,
        status="processing",
        chunk_count=0,
    )
    db.add(document)
    await db.commit()
    await db.refresh(document)
    return document


async def list_conversation_documents(
    db: AsyncSession, user_id: UUID, conversation_id: UUID
) -> list[Document]:
    await get_user_conversation(db, conversation_id, user_id)
    result = await db.execute(
        select(Document)
        .where(
            Document.user_id == user_id,
            Document.conversation_id == conversation_id,
        )
        .order_by(Document.created_at.desc())
    )
    return list(result.scalars().all())


async def get_conversation_document(
    db: AsyncSession, document_id: UUID, conversation_id: UUID, user_id: UUID
) -> Document:
    await get_user_conversation(db, conversation_id, user_id)
    result = await db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.conversation_id == conversation_id,
            Document.user_id == user_id,
        )
    )
    document = result.scalar_one_or_none()
    if document is None:
        raise NotFoundError("Document not found")
    return document


async def validate_documents_for_conversation(
    db: AsyncSession,
    *,
    conversation_id: UUID,
    user_id: UUID,
    document_ids: Optional[list[UUID]],
) -> list[UUID]:
    if not document_ids:
        return []

    await get_user_conversation(db, conversation_id, user_id)
    unique_ids = list(dict.fromkeys(document_ids))
    result = await db.execute(
        select(Document.id).where(
            Document.conversation_id == conversation_id,
            Document.user_id == user_id,
            Document.id.in_(unique_ids),
        )
    )
    found = set(result.scalars().all())
    if len(found) != len(unique_ids):
        raise ValidationError(
            "One or more documents do not belong to this conversation"
        )
    return unique_ids


async def delete_conversation_document(
    db: AsyncSession,
    *,
    document_id: UUID,
    conversation_id: UUID,
    user_id: UUID,
    vector_store: VectorStoreService,
) -> None:
    document = await get_conversation_document(
        db, document_id, conversation_id, user_id
    )
    staged_path = _staging_file_path(document_id, document.filename)
    await vector_store.delete_document(user_id=user_id, document_id=document_id)
    await db.delete(document)
    await db.commit()
    if os.path.exists(staged_path):
        os.remove(staged_path)


async def enqueue_document_job(
    memory_service: RedisMemoryService,
    *,
    document_id: UUID,
    conversation_id: UUID,
    user_id: UUID,
    filename: str,
    content_type: str,
    file_path: str,
    attempt: int = 1,
) -> None:
    payload = json.dumps(
        {
            "document_id": str(document_id),
            "conversation_id": str(conversation_id),
            "user_id": str(user_id),
            "filename": filename,
            "content_type": content_type,
            "file_path": file_path,
            "attempt": attempt,
        }
    )
    await memory_service.enqueue_document_job(payload)


async def _mark_document_failed(
    db: AsyncSession,
    *,
    document_id: UUID,
    conversation_id: UUID,
    user_id: UUID,
    safe_message: str,
) -> None:
    document = await get_conversation_document(
        db, document_id, conversation_id, user_id
    )
    document.status = "failed"
    document.error_message = safe_message[:1000]
    document.chunk_count = 0
    await db.commit()


async def process_document_upload(
    *,
    document_id: UUID,
    conversation_id: UUID,
    user_id: UUID,
    filename: str,
    content_type: str,
    file_path: str,
    embedding_service: EmbeddingService,
    vector_store: VectorStoreService,
    memory_service: Optional[RedisMemoryService] = None,
    attempt: int = 1,
) -> None:
    settings = getSettings()
    should_remove_file = True

    async with SessionLocal() as db:
        try:
            if not os.path.exists(file_path):
                raise ValidationError(
                    "Uploaded document file is no longer available for processing. Please re-upload."
                )

            pages = await run_in_threadpool(
                extract_text_pages,
                filename=filename,
                content_type=content_type,
                file_path=file_path,
            )
            chunks = await run_in_threadpool(split_pages_hierarchical, pages)
            if not chunks:
                raise ValidationError("No readable text was found in the document")

            embeddings = await embedding_service.embed_texts(
                [chunk.text for chunk in chunks]
            )
            if len(embeddings) != len(chunks):
                raise RuntimeError("Embedding provider returned an unexpected result")

            vector_chunks: list[VectorChunk] = []
            unique_parents: dict[str, str] = {}

            for index, (chunk, embedding) in enumerate(zip(chunks, embeddings)):
                page_num = chunk.page_number or 0
                unique_chunk_id = f"{document_id}:{chunk.parent_id}:{index}"
                unique_parents.setdefault(chunk.parent_id, chunk.parent_text)

                vector_chunks.append(
                    VectorChunk(
                        id=unique_chunk_id,
                        document_id=document_id,
                        user_id=user_id,
                        filename=filename,
                        page=page_num,
                        chunk_index=index,
                        content=chunk.text,
                        embedding=embedding,
                        parent_id=chunk.parent_id,
                    )
                )

            await vector_store.add_chunks(vector_chunks)

            document = await get_conversation_document(
                db, document_id, conversation_id, user_id
            )
            await db.execute(
                delete(DocumentParentChunk).where(
                    DocumentParentChunk.document_id == document_id
                )
            )
            db.add_all(
                [
                    DocumentParentChunk(
                        document_id=document_id,
                        parent_id=parent_id,
                        content=parent_text,
                    )
                    for parent_id, parent_text in unique_parents.items()
                ]
            )
            document.status = "indexed"
            document.chunk_count = len(chunks)
            document.error_message = None
            await db.commit()
            logger.info("Indexed document %s with %s chunks", document_id, len(chunks))
        except Exception as exc:
            logger.exception(
                "Document ingestion failed for %s (attempt %d)", document_id, attempt
            )
            await db.rollback()

            non_retryable = isinstance(
                exc,
                (
                    UserBaseException,
                    fitz.FileDataError,
                    UnicodeDecodeError,
                ),
            )
            can_retry = (
                not non_retryable
                and memory_service is not None
                and attempt < settings.DOCUMENT_MAX_RETRIES
                and os.path.exists(file_path)
            )
            if can_retry:
                should_remove_file = False
                await enqueue_document_job(
                    memory_service,
                    document_id=document_id,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    filename=filename,
                    content_type=content_type,
                    file_path=file_path,
                    attempt=attempt + 1,
                )
                logger.info(
                    "Re-queued document %s for retry attempt %d",
                    document_id,
                    attempt + 1,
                )
            else:
                try:
                    await _mark_document_failed(
                        db,
                        document_id=document_id,
                        conversation_id=conversation_id,
                        user_id=user_id,
                        safe_message=_safe_document_error(exc),
                    )
                except NotFoundError:
                    logger.info(
                        "Document %s was deleted while processing", document_id
                    )
        finally:
            if should_remove_file and os.path.exists(file_path):
                os.remove(file_path)


async def recover_stale_documents(memory_service: RedisMemoryService) -> None:
    """Re-queue interrupted Redis jobs and recover stale 'processing' DB rows on startup."""
    recovered_jobs = await memory_service.recover_processing_document_jobs()
    if recovered_jobs:
        logger.warning(
            "Re-queued %d interrupted document indexing job(s) on startup",
            len(recovered_jobs),
        )

    settings = getSettings()
    cutoff = datetime.now(timezone.utc) - timedelta(
        seconds=settings.DOCUMENT_STALE_TIMEOUT_SECONDS
    )

    async with SessionLocal() as db:
        result = await db.execute(
            select(Document).where(
                Document.status == "processing",
                Document.updated_at < cutoff,
            )
        )
        stale_docs = list(result.scalars().all())
        for doc in stale_docs:
            staged_path = _staging_file_path(doc.id, doc.filename)
            if os.path.exists(staged_path):
                doc.updated_at = datetime.now(timezone.utc)
                await db.commit()
                await enqueue_document_job(
                    memory_service,
                    document_id=doc.id,
                    conversation_id=doc.conversation_id,
                    user_id=doc.user_id,
                    filename=doc.filename,
                    content_type=doc.content_type,
                    file_path=staged_path,
                    attempt=1,
                )
                logger.warning("Recovered stale staged document %s", doc.id)
            else:
                doc.status = "failed"
                doc.error_message = (
                    "Document processing was interrupted. Please re-upload the document."
                )
                doc.chunk_count = 0
                await db.commit()
                logger.warning(
                    "Marked stale document %s without staged file as failed", doc.id
                )


async def run_document_worker(app_state, stop_event: asyncio.Event) -> None:
    """Background worker consuming durable Redis document indexing jobs."""
    memory_service: RedisMemoryService = app_state.redis_service
    while not stop_event.is_set():
        raw_payload: Optional[str] = None
        try:
            raw_payload = await memory_service.pop_document_job(timeout=1)
            if raw_payload is None:
                continue

            job = json.loads(raw_payload)
            await process_document_upload(
                document_id=UUID(job["document_id"]),
                conversation_id=UUID(job["conversation_id"]),
                user_id=UUID(job["user_id"]),
                filename=job["filename"],
                content_type=job["content_type"],
                file_path=job["file_path"],
                embedding_service=app_state.embedding_service,
                vector_store=app_state.vector_store_service,
                memory_service=memory_service,
                attempt=int(job.get("attempt", 1)),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Document worker failed while processing job")
            await asyncio.sleep(1)
        finally:
            if raw_payload is not None:
                try:
                    await memory_service.ack_document_job(raw_payload)
                except Exception:
                    logger.exception("Failed to acknowledge document job")
