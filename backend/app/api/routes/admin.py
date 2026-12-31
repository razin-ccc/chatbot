from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request, Security, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from auth.service import get_current_active_user
from core.database import SessionLocal, get_db
from core.errors import (
    BadRequest,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    UnknownError,
)
from core.logging import logger
from schemas.models import PendingJiraTicket, User
from schemas.schema import AdminActionResponse, PendingJiraTicketResponse
from services.email import send_approval_email, send_rejection_email
from services.jira import create_jira_issue, find_jira_issue_by_ticket_id

admin_router = APIRouter(prefix="/admin")


async def _fetch_ticket_for_update(
    db: AsyncSession, ticket_id: UUID
) -> PendingJiraTicket | None:
    """Load a ticket row with a pessimistic lock for short state transitions."""
    stmt = (
        select(PendingJiraTicket)
        .options(selectinload(PendingJiraTicket.user))
        .where(PendingJiraTicket.id == ticket_id)
        .with_for_update()
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def _revert_processing_to_pending(ticket_id: UUID) -> None:
    """Best-effort revert when Jira creation fails before producing an issue."""
    async with SessionLocal() as revert_db:
        try:
            ticket = await _fetch_ticket_for_update(revert_db, ticket_id)
            if (
                ticket is not None
                and ticket.status == "processing"
                and not ticket.jira_key
            ):
                ticket.status = "pending"
                await revert_db.commit()
        except Exception:
            await revert_db.rollback()
            logger.exception("Failed to revert processing state for ticket %s", ticket_id)


@admin_router.get(
    "/pending-tickets",
    response_model=list[PendingJiraTicketResponse],
    status_code=status.HTTP_200_OK,
)
async def get_pending_tickets(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Security(get_current_active_user, scopes=["ticket:manage"]),
):
    """Retrieve paginated pending Jira tickets."""
    stmt = (
        select(PendingJiraTicket)
        .options(selectinload(PendingJiraTicket.user))
        .where(PendingJiraTicket.status == "pending")
        .order_by(PendingJiraTicket.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    result = await db.execute(stmt)
    tickets = result.scalars().all()

    return [
        PendingJiraTicketResponse(
            id=ticket.id,
            user_id=ticket.user_id,
            user_email=ticket.user.email,
            title=ticket.title,
            description=ticket.description,
            status=ticket.status,
            created_at=ticket.created_at,
        )
        for ticket in tickets
    ]


@admin_router.post(
    "/approve-ticket/{ticket_id}",
    response_model=AdminActionResponse,
    status_code=status.HTTP_200_OK,
)
async def approve_ticket(
    request: Request,
    ticket_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Security(get_current_active_user, scopes=["ticket:manage"]),
):
    """Approve a pending ticket, create a Jira issue idempotently, and notify the user."""
    redis_service = getattr(request.app.state, "redis_service", None)
    lock_resource = f"approve_ticket:{ticket_id}"
    lock_owner = str(uuid4())
    lock_acquired = False

    if redis_service is not None:
        lock_acquired = await redis_service.acquire_lock(
            lock_resource, lock_owner, ttl_seconds=30
        )
        if not lock_acquired:
            raise ConflictError("Ticket approval is already in progress.")

    try:
        # Phase 1: short transaction to claim ticket and release DB row lock before Jira HTTP I/O.
        ticket = await _fetch_ticket_for_update(db, ticket_id)
        if not ticket:
            raise NotFoundError("Pending ticket not found")

        if ticket.jira_key:
            if ticket.status != "approved":
                ticket.status = "approved"
                ticket.approved_at = ticket.approved_at or datetime.now(timezone.utc)
                ticket.approved_by = ticket.approved_by or current_user.id
                await db.commit()

            return AdminActionResponse(
                success=True,
                message=f"Ticket was already approved. Jira issue: {ticket.jira_key}",
                jira_key=ticket.jira_key,
            )

        if ticket.status == "processing":
            if redis_service is None:
                raise ConflictError("Ticket approval is already in progress.")
            # Lock wasn't held by another worker, so this is crash recovery from a previous attempt.
        elif ticket.status != "pending":
            raise BadRequest(
                f"Ticket cannot be approved because its status is '{ticket.status}'"
            )

        ticket_title = ticket.title
        ticket_description = ticket.description
        ticket_user_id = str(ticket.user_id)
        ticket_user_email = ticket.user.email
        ticket_conversation_id = (
            str(ticket.conversation_id) if ticket.conversation_id else None
        )

        if ticket.status != "processing":
            ticket.status = "processing"
        await db.commit()

        # Phase 2: idempotent Jira lookup/creation without holding any DB row lock.
        try:
            jira_key = await find_jira_issue_by_ticket_id(str(ticket_id))
            if not jira_key:
                jira_key = await create_jira_issue(
                    title=ticket_title,
                    description=ticket_description,
                    user_id=ticket_user_id,
                    conversation_id=ticket_conversation_id,
                    ticket_id=str(ticket_id),
                )
        except ValueError:
            await _revert_processing_to_pending(ticket_id)
            logger.exception(
                "Jira is not configured while approving ticket %s", ticket_id
            )
            raise ServiceUnavailableError(
                "Jira integration is not configured. Please contact support."
            )
        except Exception:
            await _revert_processing_to_pending(ticket_id)
            logger.exception("Failed to create Jira issue for ticket %s", ticket_id)
            raise ServiceUnavailableError(
                "Unable to create Jira issue. Please try again later."
            )

        # Phase 3: short transaction to finalize approved state and jira_key.
        try:
            ticket_for_finalize = await _fetch_ticket_for_update(db, ticket_id)
            if not ticket_for_finalize:
                raise NotFoundError("Pending ticket not found")

            ticket_for_finalize.status = "approved"
            ticket_for_finalize.jira_key = jira_key
            ticket_for_finalize.approved_at = (
                ticket_for_finalize.approved_at or datetime.now(timezone.utc)
            )
            ticket_for_finalize.approved_by = (
                ticket_for_finalize.approved_by or current_user.id
            )
            await db.commit()
        except Exception:
            await db.rollback()
            logger.exception(
                "Jira issue %s created for ticket %s, but final DB commit failed",
                jira_key,
                ticket_id,
            )
            raise ServiceUnavailableError(
                "Jira issue was created, but finalizing the approval failed. Please retry."
            )

        email_sent = await send_approval_email(
            user_email=ticket_user_email,
            ticket_key=jira_key,
            ticket_title=ticket_title,
        )

        msg = "Ticket successfully approved and Jira issue created."
        if not email_sent:
            msg += " However, the email notification failed to send."

        return AdminActionResponse(
            success=True,
            message=msg,
            jira_key=jira_key,
        )
    finally:
        if redis_service is not None and lock_acquired:
            await redis_service.release_lock(lock_resource, lock_owner)


@admin_router.post(
    "/reject-ticket/{ticket_id}",
    response_model=AdminActionResponse,
    status_code=status.HTTP_200_OK,
)
async def reject_ticket(
    ticket_id: UUID,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Security(get_current_active_user, scopes=["ticket:manage"]),
):
    """Reject a pending ticket and notify the user via email."""
    ticket = await _fetch_ticket_for_update(db, ticket_id)

    if not ticket:
        raise NotFoundError("Pending ticket not found")

    if ticket.status == "processing":
        raise ConflictError("Cannot reject a ticket while approval is in progress.")

    if ticket.status != "pending":
        raise BadRequest(
            f"Ticket cannot be rejected because its status is '{ticket.status}'"
        )

    try:
        ticket_user_email = ticket.user.email
        ticket_title = ticket.title
        ticket.status = "rejected"
        await db.commit()

        email_sent = await send_rejection_email(
            user_email=ticket_user_email,
            ticket_title=ticket_title,
        )

        msg = "Ticket successfully rejected and user notified."
        if not email_sent:
            msg = "Ticket successfully rejected. However, the email notification failed to send."

        return AdminActionResponse(
            success=True,
            message=msg,
        )

    except (BadRequest, ConflictError, NotFoundError):
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        logger.exception("Failed to reject ticket %s", ticket_id)
        raise UnknownError(
            "Failed to process ticket rejection. Please try again or contact support."
        )
