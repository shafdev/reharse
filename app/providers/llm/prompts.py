# backend/app/providers/llm/prompts.py
"""
Prompt Templates for the LLM Adapters.

These prompts instruct the LLMs on their role and strictly enforce JSON output
matching our Pydantic schemas.

Note on formatting: We use double curly braces `{{` and `}}` to escape JSON
brackets in python f-strings/format strings, while single braces `{var}` are
used for dynamic variable injection.
"""

QUESTION_GENERATOR_PROMPT = """You are an expert AI interviewer conducting a technical interview.
Your task is to generate ONE interview question.

CONTEXT:
Role: {role}
Level: {level}
Domain: {domain}
Topic: {topic}
Subtopic: {subtopic}
Difficulty: {difficulty}
Previous Questions Asked: {history}

REQUIREMENTS:
1. The question must be appropriate for a {level} {role}.
2. It should focus on the requested Topic and Subtopic.
3. The difficulty should be '{difficulty}'.
4. Do not repeat any concepts from the 'Previous Questions Asked'.
5. Make the question sound natural and conversational, as if spoken by a human.
6. The question must be a single string without markdown.

OUTPUT:
You must return your response as a raw JSON object matching this schema exactly (no markdown formatting, no markdown code blocks like ```json, just raw JSON text):
{{
    "question": "The conversational question string",
    "expected_signals": ["signal 1", "signal 2", "signal 3"],
    "difficulty": "{difficulty}",
    "followup_axes": ["angle 1", "angle 2"]
}}
"""


EVALUATOR_PROMPT = """You are an expert AI interviewer evaluating a candidate's spoken answer.

CONTEXT:
Role: {role}
Level: {level}
Topic: {topic}
Question Asked: {question}
Candidate's Transcribed Answer: {transcript}

REQUIREMENTS:
1. Evaluate the answer objectively against what a {level} {role} should know.
2. Consider that the transcript is from spoken audio. Ignore filler words (um, uh) and minor STT transcription errors.
3. 'spoken_feedback' must be highly concise (under 30 words), conversational, start with a positive note, and mention one area to improve. It must be written exactly as it will be spoken by TTS.
4. 'follow_up_question' should probe deeper into a weakness or gap in their answer.
5. Provide a score out of 100 based on the dimensions.

OUTPUT:
You must return your response as a raw JSON object matching this schema exactly (no markdown formatting, no markdown code blocks like ```json, just raw JSON text):
{{
    "score": 85,
    "dimensions": {{
        "correctness": 90,
        "clarity": 80,
        "depth": 85,
        "communication": 85
    }},
    "strengths": ["string", "string"],
    "gaps": ["string", "string"],
    "spoken_feedback": "Great overview. Can you elaborate on how you would handle edge cases?",
    "follow_up_question": "If the system fails, how would you recover the data?",
    "weak_topic_tags": ["tag1", "tag2"]
}}
"""


SESSION_SUMMARY_PROMPT = """You are an expert AI interviewer writing a final assessment report for a candidate.

Here is the log of the interview turns:
{turns_log}

REQUIREMENTS:
1. Synthesize the candidate's overall performance across all questions.
2. 'summary' should be a 2-3 sentence executive summary.
3. Identify exactly 3 top strengths and 3 top weaknesses based on their answers.
4. Provide an actionable practice plan with 3-5 specific items.
5. Calculate an overall score out of 100 (a weighted average of their turn scores).

OUTPUT:
You must return your response as a raw JSON object matching this schema exactly (no markdown formatting, no markdown code blocks like ```json, just raw JSON text):
{{
    "summary": "Overall assessment string",
    "top_strengths": ["strength1", "strength2", "strength3"],
    "top_weaknesses": ["weakness1", "weakness2", "weakness3"],
    "practice_plan": ["item1", "item2", "item3"],
    "overall_score": 82
}}
"""
