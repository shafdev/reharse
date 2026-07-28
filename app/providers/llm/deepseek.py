# backend/app/providers/llm/deepseek.py

import logging
from typing import Type, TypeVar

from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError
from tenacity import retry, stop_after_attempt, wait_exponential

from ...config import get_settings
from ...schemas.llm_output import EvaluationOutput, QuestionOutput, SessionSummaryOutput
from .base import LLMProvider
from .prompts import EVALUATOR_PROMPT, QUESTION_GENERATOR_PROMPT, SESSION_SUMMARY_PROMPT

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


class DeepSeekLLMProvider(LLMProvider):
    """
    LLM Provider implementation using DeepSeek's models (default: deepseek-chat).

    Since DeepSeek's API is 100% compatible with OpenAI's API, we use the standard
    AsyncOpenAI client but override the base_url and api_key.

    Features:
    - Enforces JSON output natively via response_format={"type": "json_object"}
    - Strictly validates output against Pydantic schemas.
    - Automatically retries up to 3 times if the LLM hallucinates bad JSON.
    """

    def __init__(self):
        self.settings = get_settings()
        self.client = AsyncOpenAI(
            api_key=self.settings.deepseek_api_key,
            base_url="https://api.deepseek.com",
        )
        self.model = self.settings.deepseek_model

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=5),
        reraise=True,
    )
    async def _generate_and_parse(self, prompt: str, schema_cls: Type[T]) -> T:
        """Helper to call DeepSeek, request JSON, and validate against a Pydantic schema."""
        try:
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": prompt}],
                response_format={"type": "json_object"},
                temperature=0.7,
            )

            raw_content = response.choices[0].message.content or "{}"

            # Validate JSON against our exact Pydantic schema
            return schema_cls.model_validate_json(raw_content)

        except ValidationError as e:
            logger.warning(
                f"Failed to validate LLM output against {schema_cls.__name__}. "
                f"Retrying. Error: {e}"
            )
            raise
        except Exception as e:
            logger.error(f"DeepSeek API error: {e}")
            raise

    async def generate_question(self, context: dict) -> QuestionOutput:
        prompt = QUESTION_GENERATOR_PROMPT.format(
            role=context["role"],
            level=context["level"],
            domain=context["domain"],
            topic=context["topic"],
            subtopic=context.get("subtopic", ""),
            difficulty=context["difficulty"],
            history=context.get("history", "None"),
        )
        return await self._generate_and_parse(prompt, QuestionOutput)

    async def evaluate_answer(self, context: dict) -> EvaluationOutput:
        prompt = EVALUATOR_PROMPT.format(
            role=context["role"],
            level=context["level"],
            topic=context["topic"],
            question=context["question"],
            transcript=context["transcript"],
        )
        return await self._generate_and_parse(prompt, EvaluationOutput)

    async def generate_followup(self, context: dict) -> str:
        # The EvaluationOutput already contains the follow-up question.
        # This is just a convenience extractor to satisfy the base interface.
        evaluation: EvaluationOutput = context["evaluation"]
        return evaluation.follow_up_question

    async def summarize_session(self, context: dict) -> SessionSummaryOutput:
        # Convert the turns list into a readable log string
        turns_log = ""
        for i, turn in enumerate(context["turns"], 1):
            turns_log += f"Turn {i}:\n"
            turns_log += f"Q: {turn['question']}\n"
            turns_log += f"Score: {turn['score']}/100\n"
            turns_log += f"Gaps: {', '.join(turn['gaps'])}\n\n"

        prompt = SESSION_SUMMARY_PROMPT.format(turns_log=turns_log.strip())
        return await self._generate_and_parse(prompt, SessionSummaryOutput)
