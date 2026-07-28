# backend/app/providers/llm/base.py
#
# Abstract base class for all LLM providers.
# Concrete implementations: OpenAILLMProvider (Component 07), DeepSeekLLMProvider (Component 08).
#
# All methods accept a context dict and return validated Pydantic models.
# Implementors are responsible for:
#   - Constructing the prompt from the context dict
#   - Calling the LLM API
#   - Parsing and validating the JSON response
#   - Retrying on parse/validation failure (up to 3 attempts recommended)

from abc import ABC, abstractmethod

from ...schemas.llm_output import EvaluationOutput, QuestionOutput, SessionSummaryOutput


class LLMProvider(ABC):
    """Abstract interface for all LLM providers."""

    @abstractmethod
    async def generate_question(self, context: dict) -> QuestionOutput:
        """Generate one interview question.

        Required context keys:
            role (str)       — e.g. "Backend Engineer"
            level (str)      — "junior" | "mid" | "senior" | "staff"
            domain (str)     — "swe" | "data" | "ml" | "behavioral"
            topic (str)      — e.g. "System Design"
            subtopic (str)   — e.g. "Caching" (can be empty string)
            difficulty (str) — "easy" | "medium" | "hard"
        """

    @abstractmethod
    async def evaluate_answer(self, context: dict) -> EvaluationOutput:
        """Score and give feedback on a candidate's spoken answer.

        Required context keys:
            question (str)   — the question that was asked
            transcript (str) — the candidate's spoken answer (transcribed text)
            role (str)       — job role
            level (str)      — seniority level
            topic (str)      — the topic of the question
        """

    @abstractmethod
    async def generate_followup(self, context: dict) -> str:
        """Return a follow-up question string for this turn.

        In practice, follow_up_question is embedded in EvaluationOutput.
        This method extracts it. Provided for interface completeness.

        Required context keys:
            evaluation (EvaluationOutput) — the evaluation from this turn
        """

    @abstractmethod
    async def summarize_session(self, context: dict) -> SessionSummaryOutput:
        """Generate an end-of-session summary across all turns.

        Required context keys:
            turns (list[dict]) — each dict must have:
                question (str)
                score (int)
                gaps (list[str])
        """
