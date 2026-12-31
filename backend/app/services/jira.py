from typing import Optional
import httpx

from core.config import getSettings
from core.logging import logger

JIRA_SUMMARY_MAX_LENGTH = 255


def build_ticket_label(ticket_id: str) -> str:
    """Return a deterministic, JQL-safe label tying a Jira issue to a pending ticket."""
    return f"chatbot-ticket-{ticket_id}"


def normalize_jira_domain(domain: str) -> str:
    """Return a Jira base URL with scheme and no trailing slash."""
    normalized = domain.strip().rstrip("/")
    if not normalized.startswith("http"):
        normalized = f"https://{normalized}"
    return normalized


def build_jira_browse_url(ticket_key: str, *, domain: str | None = None) -> str:
    """Build a browse URL for a Jira issue key."""
    settings = getSettings()
    raw_domain = domain or settings.JIRA_DOMAIN
    if not raw_domain:
        return ""
    return f"{normalize_jira_domain(raw_domain)}/browse/{ticket_key}"


def text_to_adf(text: str) -> dict:
    """Convert plain text to Atlassian Document Format required by Jira Cloud API v3."""
    lines = text.split("\n")
    content: list[dict] = []
    for index, line in enumerate(lines):
        if line:
            content.append({"type": "text", "text": line})
        if index < len(lines) - 1:
            content.append({"type": "hardBreak"})
    if not content:
        content = [{"type": "text", "text": "(no description)"}]
    return {
        "type": "doc",
        "version": 1,
        "content": [{"type": "paragraph", "content": content}],
    }


def build_issue_description(
    description: str,
    *,
    user_id: str | None = None,
    conversation_id: str | None = None,
    ticket_id: str | None = None,
) -> str:
    """Append reporter metadata so engineering can trace the chat session."""
    sections = [description.strip()]
    metadata_lines = []
    if ticket_id:
        metadata_lines.append(f"Pending ticket ID: {ticket_id}")
    if user_id:
        metadata_lines.append(f"Reporter user ID: {user_id}")
    if conversation_id:
        metadata_lines.append(f"Conversation ID: {conversation_id}")
    if metadata_lines:
        sections.append("---\nReported via chatbot\n" + "\n".join(metadata_lines))
    return "\n\n".join(section for section in sections if section)


def _require_jira_config():
    settings = getSettings()
    if not all(
        [
            settings.JIRA_DOMAIN,
            settings.JIRA_EMAIL,
            settings.JIRA_API_TOKEN,
            settings.JIRA_PROJECT_KEY,
        ]
    ):
        logger.error("Jira credentials not fully configured.")
        raise ValueError(
            "Jira credentials not configured. Please configure JIRA_DOMAIN, JIRA_EMAIL, JIRA_API_TOKEN, and JIRA_PROJECT_KEY."
        )
    return settings


async def find_jira_issue_by_ticket_id(ticket_id: str) -> Optional[str]:
    """Look up an existing Jira issue created for ticket_id to enforce idempotency."""
    settings = _require_jira_config()
    domain = normalize_jira_domain(settings.JIRA_DOMAIN)
    url = f"{domain}/rest/api/3/search/jql"
    auth = (settings.JIRA_EMAIL, settings.JIRA_API_TOKEN)
    label = build_ticket_label(ticket_id)
    jql = f'project = "{settings.JIRA_PROJECT_KEY}" AND labels = "{label}"'

    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(
                url,
                params={"jql": jql, "fields": "key", "maxResults": 1},
                auth=auth,
                timeout=10.0,
            )
            if response.status_code in (404, 410):
                logger.warning(
                    "Jira JQL search endpoint returned %s; skipping pre-check",
                    response.status_code,
                )
                return None
            response.raise_for_status()
            issues = response.json().get("issues") or []
            if issues:
                return issues[0].get("key")
            return None
        except httpx.RequestError as e:
            logger.error("Jira search request failed: %s", e)
            raise Exception("Failed to connect to Jira API.") from e
        except httpx.HTTPStatusError as e:
            logger.error("Jira search API error response: %s", e.response.text)
            raise Exception(
                f"Jira API returned error status: {e.response.status_code}"
            ) from e


async def create_jira_issue(
    title: str,
    description: str,
    *,
    user_id: str | None = None,
    conversation_id: str | None = None,
    ticket_id: str | None = None,
) -> str:
    """
    Create a Jira issue in the configured project using the REST API.
    Returns the issue key (e.g. KAN-123).
    """
    settings = _require_jira_config()
    domain = normalize_jira_domain(settings.JIRA_DOMAIN)
    url = f"{domain}/rest/api/3/issue"
    auth = (settings.JIRA_EMAIL, settings.JIRA_API_TOKEN)

    full_description = build_issue_description(
        description,
        user_id=user_id,
        conversation_id=conversation_id,
        ticket_id=ticket_id,
    )

    fields: dict = {
        "project": {"key": settings.JIRA_PROJECT_KEY},
        "summary": title.strip()[:JIRA_SUMMARY_MAX_LENGTH],
        "description": text_to_adf(full_description),
        "issuetype": {"name": settings.JIRA_ISSUE_TYPE},
    }
    if ticket_id:
        fields["labels"] = [build_ticket_label(ticket_id)]

    payload = {"fields": fields}

    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(url, json=payload, auth=auth, timeout=10.0)
            response.raise_for_status()
            data = response.json()
            issue_key = data.get("key")
            if not issue_key:
                raise ValueError("Jira API response missing issue key")
            return issue_key
        except httpx.RequestError as e:
            logger.error("Jira request failed: %s", e)
            raise Exception("Failed to connect to Jira API.") from e
        except httpx.HTTPStatusError as e:
            logger.error("Jira API error response: %s", e.response.text)
            raise Exception(
                f"Jira API returned error status: {e.response.status_code}"
            ) from e
