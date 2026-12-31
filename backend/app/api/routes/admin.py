from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Security, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from auth.service import get_current_active_user
from core.database import get_db
from core.errors import (
    BadRequest,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    UnknownError,
)
from core.logging import logger
from schemas.models import PendingJiraTicket, User
from schemas.schema import PendingJiraTicketResponse, AdminActionResponse
from services.jira import create_jira_issue, find_jira_issue_by_dedup_key
from services.email import send_approval_email, send_rejection_email

admin_router = APIRouter(prefix="/admin")

# A ticket left in "processing" longer than this is treated as abandoned and
# may be retried. The dedup key embedded in Jira prevents creating a duplicate
# issue if Jira already created one before the crash.
JIRA_APPROVAL_STALE_MINUTES = 10


def _is_stale(ticket: PendingJiraTicket) -> bool:
    if ticket.created_at is None:
        return False
    created_at = ticket.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - created_at > timedelta(
        minutes=JIRA_APPROVAL_STALE_MINUTES
    )


async def recover_stale_approvals(db: AsyncSession) -> int:
    """Reset abandoned ``processing`` tickets back to ``pending``.

    Safe to run on startup: a ticket that already has a ``jira_key`` is never
    touched, and retries of recovered tickets locate any Jira issue created
    before the crash via the dedup key embedded in the issue description.
    Returns the number of tickets recovered.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=JIRA_APPROVAL_STALE_MINUTES)
    result = await db.execute(
        select(PendingJiraTicket).where(
            PendingJiraTicket.status == "processing",
            PendingJiraTicket.jira_key.is_(None),
            PendingJiraTicket.created_at < cutoff,
        )
    )
    tickets = result.scalars().all()
    for ticket in tickets:
        ticket.status = "pending"
    if tickets:
        await db.commit()
    return len(tickets)


async def _fetch_ticket_for_update(
    db: AsyncSession, ticket_id: UUID
) -> PendingJiraTicket | None:
    """Load a ticket row with a pessimistic lock for state transitions."""
    stmt = (
        select(PendingJiraTicket)
        .options(selectinload(PendingJiraTicket.user))
        .where(PendingJiraTicket.id == ticket_id)
        .with_for_update()
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


@admin_router.get(
    "/pending-tickets",
    response_model=list[PendingJiraTicketResponse],
    status_code=status.HTTP_200_OK,
)
async def get_pending_tickets(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Security(get_current_active_user, scopes=["ticket:manage"]),
):
    """Retrieve all pending Jira tickets."""
    stmt = (
        select(PendingJiraTicket)
        .options(selectinload(PendingJiraTicket.user))
        .where(PendingJiraTicket.status == "pending")
        .order_by(PendingJiraTicket.created_at.desc())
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


async def _commit_approval(
    db: AsyncSession,
    ticket_id: UUID,
    jira_key: str,
    current_user: User,
) -> PendingJiraTicket:
    """Re-acquire the lock, double-check idempotency, and commit the approval."""
    ticket = await _fetch_ticket_for_update(db, ticket_id)
    if not ticket:
        raise NotFoundError("Pending ticket not found")

    if ticket.jira_key:
        # Another approver (or a recovered retry) already created the issue.
        return ticket

    ticket.status = "approved"
    ticket.jira_key = jira_key
    ticket.approved_at = datetime.now(timezone.utc)
    ticket.approved_by = current_user.id
    await db.commit()
    await db.refresh(ticket)
    return ticket


@admin_router.post(
    "/approve-ticket/{ticket_id}",
    response_model=AdminActionResponse,
    status_code=status.HTTP_200_OK,
)
async def approve_ticket(
    ticket_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Security(get_current_active_user, scopes=["ticket:manage"]),
):
    """Approve a pending ticket, create a Jira issue, and notify the user via email.

    The database row lock is released before the Jira HTTP call so a slow or
    failing Jira does not block other approvals. The ticket is marked
    ``processing`` in a short transaction first, then Jira is called outside
    the lock. A dedup key embedded in the issue description lets a retry locate
    an issue created before a crash instead of creating a duplicate.
    """
    # Phase 1: eligibility + short-lived lock. Commit quickly to release the lock.
    ticket = await _fetch_ticket_for_update(db, ticket_id)

    if not ticket:
        raise NotFoundError("Pending ticket not found")

    if ticket.jira_key:
        return AdminActionResponse(
            success=True,
            message=f"Ticket was already approved. Jira issue: {ticket.jira_key}",
            jira_key=ticket.jira_key,
        )

    if ticket.status == "processing":
        if not _is_stale(ticket):
            raise ConflictError("Ticket approval is already in progress.")
        # Abandoned attempt: fall through and retry (dedup lookup protects against duplicates).

    if ticket.status != "pending":
        raise BadRequest(
            f"Ticket cannot be approved because its status is '{ticket.status}'"
        )

    ticket.status = "processing"
    ticket.approved_by = ticket.approved_by or current_user.id
    ticket.approved_at = ticket.approved_at or datetime.now(timezone.utc)
    await db.commit()  # release the row lock before calling Jira

    dedup_key = str(ticket.id)
    jira_key: str | None = None
    try:
        jira_key = await find_jira_issue_by_dedup_key(dedup_key)
        if jira_key is None:
            jira_key = await create_jira_issue(
                title=ticket.title,
                description=ticket.description,
                user_id=str(ticket.user_id),
                conversation_id=(
                    str(ticket.conversation_id) if ticket.conversation_id else None
                ),
                dedup_key=dedup_key,
            )
    except ValueError:
        # Jira not configured: leave the ticket retryable.
        ticket.status = "pending"
        await db.commit()
        logger.exception("Jira is not configured while approving ticket %s", ticket_id)
        raise ServiceUnavailableError(
            "Jira integration is not configured. Please contact support."
        )
    except Exception:
        ticket.status = "pending"
        await db.commit()
        logger.exception("Failed to create Jira issue for ticket %s", ticket_id)
        raise ServiceUnavailableError(
            "Unable to create Jira issue. Please try again later."
        )

    # Phase 3: commit the approval under a fresh short lock; idempotent if already approved.
    try:
        ticket = await _commit_approval(db, ticket_id, jira_key, current_user)
    except Exception:
        await db.rollback()
        raise

    jira_key = ticket.jira_key or jira_key
    email_sent = await send_approval_email(
        user_email=ticket.user.email,
        ticket_key=jira_key,
        ticket_title=ticket.title,
    )

    msg = "Ticket successfully approved and Jira issue created."
    if not email_sent:
        msg += " However, the email notification failed to send."

    return AdminActionResponse(
        success=True,
        message=msg,
        jira_key=jira_key,
    )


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
        ticket.status = "rejected"
        await db.commit()

        email_sent = await send_rejection_email(
            user_email=ticket.user.email,
            ticket_title=ticket.title,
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
