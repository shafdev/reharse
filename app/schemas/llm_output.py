from pydantic import BaseModel, Field


class QuestionOutput(BaseModel):
    question: str
    topic: str = ""
    difficulty: str = ""


class EvaluationOutput(BaseModel):
    score: int = Field(ge=0, le=100)
    strengths: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    feedback: str = ""
    follow_up_question: str = ""


class SessionSummaryOutput(BaseModel):
    summary: str
    strengths: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
