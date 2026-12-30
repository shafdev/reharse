"""Interview presets shared by text and voice conversations."""
from enum import StrEnum


class InterviewType(StrEnum):
    SYSTEM_DESIGN = "System design"
    BEHAVIOURAL = "Behavioural"
    CODING = "Coding discussion"
    PROJECT = "Project interview"


OPENING_QUESTIONS = {
    InterviewType.SYSTEM_DESIGN: (
        "Design a service that sends email notifications. "
        "How would you keep a slow email provider from blocking the API?"
    ),
    InterviewType.BEHAVIOURAL: (
        "Tell me about a time you disagreed with a teammate. How did you handle it?"
    ),
    InterviewType.CODING: (
        "Given a stream of request IDs, how would you find the first ID that appears twice?"
    ),
    InterviewType.PROJECT: (
        "Which project would you like to discuss, and what part of it did you personally build?"
    ),
}


def interview_prompt(conversation: dict, default: str) -> str:
    topic = conversation.get("interview_type")
    if not topic:
        return default
    return (
        f"Interview type: {topic}. You are the interviewer. The first question is in the transcript. "
        "Ask one concise follow-up at a time based on the candidate's last answer. "
        "Explore their reasoning and trade-offs. Let them answer before offering a solution. "
        "Keep questions conversational and easy to understand aloud. Use plain text."
    )
