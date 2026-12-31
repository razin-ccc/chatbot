import asyncio
import json

from fastapi import Request

from core.config import getSettings
from core.database import SessionLocal
from core.logging import logger
from schemas.chat import ChatRequest, ChatStreamDelta, ChatStreamResponse
from schemas.models import User
from services.documents import list_conversation_documents
from services.graph.state import AgentState
from services.streaming import persist_turn


async def prepare_context(
    chat_request: ChatRequest,
    current_user: User,
    memory_service,
    gemini_service,
) -> AgentState:
    async with SessionLocal() as db:
        conversation_docs = await list_conversation_documents(
            db, current_user.id, chat_request.conversation_id
        )
        indexed_docs = [doc for doc in conversation_docs if doc.status == "indexed"]

        document_ids = [doc.id for doc in indexed_docs]
        document_filenames = [doc.filename for doc in indexed_docs]
        has_documents = len(document_ids) > 0

        history, summary = await memory_service.get_conversation_state(
            user_id=current_user.id,
            conversation_id=chat_request.conversation_id,
            db=db,
            gemini=gemini_service,
        )

    return {
        "user_id": current_user.id,
        "conversation_id": chat_request.conversation_id,
        "user_message": chat_request.message,
        "has_documents": has_documents,
        "document_ids": document_ids,
        "document_filenames": document_filenames,
        "history": history,
        "context_summary": summary,
        "route": "chat",
        "route_reason": "",
        "grounded_prompt": None,
        "sources": None,
        "final_response": None,
    }


async def _execute_turn_and_persist(
    *,
    app_state,
    initial_state: AgentState,
    config: dict,
    chat_request: ChatRequest,
    current_user: User,
    queue: asyncio.Queue[str | None],
) -> None:
    memory_service = app_state.redis_service
    gemini_service = app_state.gemini_service
    full_model_response = ""
    buffered_sources = None
    prepared_messages = list(initial_state["history"])
    final_context_summary = initial_state["context_summary"]

    try:
        async for event in app_state.agent_graph.astream(
            initial_state, config, stream_mode="custom"
        ):
            event_name = event.get("event")

            if event_name == "token":
                chunk = event.get("content", "")
                full_model_response += chunk
                delta = ChatStreamDelta(content=chunk)
                response = ChatStreamResponse(success=True, data=delta)
                await queue.put(f"data: {response.model_dump_json(by_alias=True)}\n\n")

            elif event_name == "sources":
                buffered_sources = event.get("sources")

            elif event_name == "done":
                if "prepared_messages" in event:
                    prepared_messages = event["prepared_messages"]
                if "context_summary" in event:
                    final_context_summary = event["context_summary"]

        final_delta = ChatStreamDelta(
            content="", finishReason="STOP", sources=buffered_sources
        )
        final_response = ChatStreamResponse(success=True, data=final_delta)
        await queue.put(f"data: {final_response.model_dump_json(by_alias=True)}\n\n")

        await persist_turn(
            memory_service=memory_service,
            gemini=gemini_service,
            user_id=current_user.id,
            conversation_id=chat_request.conversation_id,
            user_message=chat_request.message,
            model_response=full_model_response,
            prepared_messages=prepared_messages,
            context_summary=final_context_summary,
        )
    except Exception:
        logger.exception("Stream Generation Failed for %s", chat_request.conversation_id)
        error_data = {
            "success": False,
            "error": {
                "code": "STREAM_GENERATION_FAILED",
                "message": "Failed to generate a response. Please try again.",
            },
        }
        await queue.put(f"data: {json.dumps(error_data)}\n\n")
    finally:
        await queue.put(None)


async def run_graph_stream(
    request: Request,
    chat_request: ChatRequest,
    current_user: User,
):
    app_state = request.app.state
    memory_service = app_state.redis_service
    gemini_service = app_state.gemini_service
    settings = getSettings()

    initial_state = await prepare_context(
        chat_request=chat_request,
        current_user=current_user,
        memory_service=memory_service,
        gemini_service=gemini_service,
    )

    config = {
        "configurable": {
            "gemini": gemini_service,
            "memory_service": memory_service,
            "embedding_service": app_state.embedding_service,
            "vector_store": app_state.vector_store_service,
            "reranker_service": app_state.reranker_service,
            "settings": settings,
        }
    }

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    turn_task = asyncio.create_task(
        _execute_turn_and_persist(
            app_state=app_state,
            initial_state=initial_state,
            config=config,
            chat_request=chat_request,
            current_user=current_user,
            queue=queue,
        )
    )

    active_tasks: set[asyncio.Task] | None = getattr(app_state, "active_turn_tasks", None)
    if active_tasks is not None:
        active_tasks.add(turn_task)
        turn_task.add_done_callback(active_tasks.discard)

    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                if await request.is_disconnected():
                    return
                continue

            if item is None:
                break

            if await request.is_disconnected():
                return

            yield item
    except asyncio.CancelledError:
        # HTTP connection closed by client; leave turn_task running so persistence completes.
        return
