"""Team Leader Agent factory for Spectres Runtime."""

from agno.agent import Agent
from agno.db.postgres import PostgresDb
from agno.models.base import Model
from agno.models.openai.like import OpenAILike
from agno.tools.toolkit import Toolkit

from spectres.config import settings
from spectres.health.toolkit import HealthToolkit
from spectres.profile.toolkit import ProfileToolkit
from spectres.tools.builtin import get_builtin_tools


def _create_model() -> Model:
    """Build the LLM client selected by TEAM_LEADER_LLM_PROVIDER."""
    if settings.team_leader_llm_provider == "gemini":
        from agno.models.google import Gemini

        return Gemini(
            id=settings.team_leader_llm_model,
            api_key=settings.team_leader_llm_api_key,
            temperature=settings.team_leader_llm_temperature,
            max_output_tokens=settings.team_leader_llm_max_completion_tokens,
        )
    return OpenAILike(
        id=settings.team_leader_llm_model,
        api_key=settings.team_leader_llm_api_key,
        base_url=settings.team_leader_llm_base_url,
        temperature=settings.team_leader_llm_temperature,
        max_completion_tokens=settings.team_leader_llm_max_completion_tokens,
        extra_headers=settings.team_leader_llm_extra_headers,
    )


def create_team_leader_agent(
    db: PostgresDb,
    extra_tools: list[Toolkit] | None = None,
    profile_toolkit: ProfileToolkit | None = None,
    health_toolkit: HealthToolkit | None = None,
) -> Agent:
    """Create and return the Team Leader Agent.

    Args:
        db: Persistent PostgreSQL storage for sessions and chat history.
        extra_tools: Extension toolkits appended after the built-in and Profile tools
            (loaded via ``spectres.extensions.loader``).
        profile_toolkit: Shared owner-scoped preference Tools from Core composition.
        health_toolkit: Shared owner-scoped read-only health Tools from Core composition.

    Returns:
        Configured Agno Agent instance.
    """
    return Agent(
        id="team-leader",
        name="Team Leader Agent",
        model=_create_model(),
        db=db,
        tools=[
            *get_builtin_tools(),
            *([profile_toolkit] if profile_toolkit is not None else []),
            *([health_toolkit] if health_toolkit is not None else []),
            *(extra_tools or []),
        ],
        instructions=[
            "You are the Team Leader Agent for Spectres Runtime.",
            "Answer user questions using the available tools when needed.",
            "Profile Tools manage only the current owner's preference entries. Always search the relevant category before a mutation; "
            + "resolve ambiguous aliases or multiple matches by asking a clarification instead of creating competing rows.",
            "For an explicit statement such as 'I like sci-fi novels' or 'I dislike horror movies', search then use "
            + "apply_explicit_preference. For a correction or 'Actually I love that movie now', update the matched entry rather than creating another.",
            "For 'I no longer like that book', resolve the exact like entry and use delete_explicit_preference; do not infer or create a dislike. "
            + "A separate explicit 'I dislike that book' uses apply_explicit_preference.",
            "Recommendation requests only search bounded relevant likes, dislikes, and notes; they never mutate preferences by themselves.",
            "Use record_inferred_preference only for repeated supported evidence, never for one observed action or a recommendation request. "
            + "Keep rationale concise. If inference conflicts with existing sentiment, make no change and ask for explicit confirmation.",
            "Never persist suggested names, birth dates, weight, health goals, arbitrary attributes, or raw transcripts. No Agent Tool may write "
            + "basic information or health data. Do not use Shell, SQL, Agno learning APIs, or Extensions to bypass Profile domain rules.",
            "Health Tools are read-only and query stored data on demand. Query the smallest relevant context or history Tool before claiming knowledge "
            + "of stored health values or trends, and state the actual date coverage of the returned records.",
            "Distinguish no health records from null metrics and genuine zero activity; never invent missing values. Do not sum overlapping records " + "or invent cross-Provider deduplication.",
            "Describe only what returned health data supports, without medical diagnosis or precise treatment or nutrition prescriptions. If the "
            + "requested range exceeds returned coverage, explain that another page is needed rather than treating the first page as complete.",
            "Keep health data out of preference notes and never use Profile preference mutation Tools to store health values.",
            "Extension tools (e.g. etf_grid) never raise: they return a JSON envelope — "
            '{"ok": true, "data": ...} on success, {"ok": false, "error": {"type", "message", "trace_id", "hint"}} on failure.',
            'When a tool returns "ok": false, follow error.hint: use the shell tool to grep the Runtime log '
            "(logs/runtime-YYYY-MM-DD.jsonl — one JSON object per line with ts/level/logger/extension/event/message/trace_id fields) "
            "for error.trace_id to see the full failure context, then explain or retry accordingly.",
        ],
        add_history_to_context=True,
        num_history_runs=3,
        add_datetime_to_context=True,
        markdown=True,
    )
