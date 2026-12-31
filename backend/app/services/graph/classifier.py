import re
from typing import Literal

from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel

from services.graph.state import AgentState, Route

WEATHER_PATTERNS = [
    r"\b(?:weather|forecast)\s+(?:in|for|at|today|tomorrow|tonight|this\s+week)\b",
    r"\bwhat(?:'s| is)\s+the\s+(?:weather|temperature|forecast)\b",
    r"\bwill it (?:rain|snow)\b",
    r"\b(?:how hot|how cold|uv index|wind speed|relative humidity)\b",
    r"\b\d+\s*(?:celsius|fahrenheit)\b",
]

BUG_PATTERNS = [
    r"\b(?:report|submit|file|log)\s+(?:a\s+)?(?:bug|issue|ticket)\b",
    r"\b(?:the\s+)?(?:app|application|site|website|page|chat|upload|login|button|dashboard)\s+(?:is\s+|keeps\s+)?(?:broken|crashing|not working|failing)\b",
    r"\bfound\s+(?:a\s+)?bug\b",
]

RAG_PATTERNS = [
    r"\b(?:in|from|about|search|summarize|analyze|check|read|cite|quote)\s+(?:(?:the|my|this)\s+)?(?:(?:uploaded|attached)\s+)?(?:doc|docs|document|documents|file|files|pdf|pdfs|report|text)\b",
    r"\b(?:summarize|summary\s+of)\s+(?:it|(?:the\s+)?(?:(?:uploaded|attached)\s+)?(?:doc|document|file|pdf))\b",
    r"\bwhat\s+does\s+(?:the\s+)?(?:(?:uploaded|attached)\s+)?(?:doc|document|file|pdf|report)\s+say\b",
    r"\bpage\s+\d+\b",
]


def rule_based_route(message: str, has_documents: bool) -> Route | None:
    message_lower = message.lower().strip()

    weather_match = any(re.search(p, message_lower) for p in WEATHER_PATTERNS)
    bug_match = any(re.search(p, message_lower) for p in BUG_PATTERNS)
    rag_match = has_documents and any(re.search(p, message_lower) for p in RAG_PATTERNS)

    matched: list[Route] = []
    if weather_match:
        matched.append("weather")
    if bug_match:
        matched.append("bug_report")
    if rag_match:
        matched.append("rag")

    # Only use fast-path when exactly one high-precision intent matches.
    if len(matched) == 1:
        return matched[0]
    return None


class RouteDecision(BaseModel):
    route: Literal["chat", "rag", "weather", "bug_report"]
    reason: str


async def classifier(state: AgentState, config: RunnableConfig) -> dict:
    message = state.get("user_message", "")
    has_docs = state.get("has_documents", False)

    # Rule-based fast path
    route = rule_based_route(message, has_docs)
    if route:
        reason = f"Matched rule for {route}"
        if route == "rag" and not has_docs:
            route = "chat"
            reason = "No indexed documents; falling back to chat."
        return {"route": route, "route_reason": reason}

    # LLM structured classification
    gemini = config["configurable"]["gemini"]
    document_filenames = state.get("document_filenames", [])
    filenames_str = ", ".join(document_filenames) if document_filenames else "None"

    system_prompt = f"""
You are an intelligent router. Classify the user's intent into one of four routes: 'chat', 'rag', 'weather', or 'bug_report'.
The user currently has_uploaded_documents: {has_docs}.
If they have uploaded documents, the filenames are: {filenames_str}.
Rules:
- If the user asks about real-time weather or a weather forecast for a place, route to 'weather'.
- If the user is reporting that THIS chatbot application itself (or its UI/upload/login/buttons) is broken or failing, route to 'bug_report'.
- If has_uploaded_documents is True and the user asks about topics, errors, issues, numbers, chapters, or facts inside their uploaded documents, route to 'rag' (NOT 'bug_report' or 'weather').
- If the user just wants to chat, route to 'chat'.
- If route is 'rag' but has_uploaded_documents is False, fallback to 'chat'.
"""

    decision: RouteDecision = await gemini.classify_json(
        system_prompt=system_prompt, user_prompt=message, schema=RouteDecision
    )

    final_route = decision.route
    final_reason = decision.reason

    if final_route == "rag" and not has_docs:
        final_route = "chat"
        final_reason = "No indexed documents; falling back to chat."

    return {"route": final_route, "route_reason": final_reason}
