"""Optional repeatability check with synthetic transcripts only. Costs real model requests."""
import asyncio
import os
from contextlib import aclosing
from statistics import mean

import pytest

from app.config import get_settings
from app.feedback import evaluation_request, verified_report
from app.interviews import InterviewType
from app.providers.llm.openai import OpenAILLMProvider

# Ordered practice examples. Check both the ordering and stability before displaying averages.
EXAMPLES = {
    InterviewType.PROJECT: (
        "What did you personally build, and how did you choose the solution?",
        "What changed? How do you know?",
        [
            ("The team worked on the backend. We used a queue.",
             "It was better. Everyone liked it."),
            ("I added a worker because the API was slow.", "API calls became faster in a test."),
            ("I designed the queue while my teammate owned delivery. Sending email inline blocked "
             "checkout for two seconds. A queue added operational work but isolated retries.",
             "I replayed the same traffic on both builds. P95 went from 2 s to 90 ms. "
             "We still needed production measurements for delivery time."),
        ],
    ),
    InterviewType.SYSTEM_DESIGN: (
        "What load and availability do you need? Explain the design.",
        "Compare alternatives and handle a worker crash during delivery.",
        [
            ("Use some servers and a database.", "I like databases. Crashes should be rare."),
            ("We need high availability. My API writes jobs to a queue.",
             "A worker retries failed jobs because the network can fail."),
            ("Assume 1000 requests per second and 99.9% acceptance. Write a job and outbox "
             "atomically, then publish to a partitioned queue. Scale workers by backlog.",
             "Inline delivery cuts queue overhead but could violate our 100 ms acceptance goal. "
             "Retry with a provider idempotency key after a crash. Inject crashes around ack "
             "and check duplicate deliveries, queue lag and acceptance latency."),
        ],
    ),
    InterviewType.CODING: (
        "Find the first duplicate ID in stream order. Clarify inputs and explain the algorithm.",
        "Explain time, memory and edge cases. What alternative could you use?",
        [
            ("I'll sort all the events and take the smallest ID.",
             "Sorting is constant time. I don't need any tests."),
            ("I want the first repeated value. Keep seen IDs and check each item.",
             "The loop takes time. I'd try a list with no duplicates."),
            ("For [3,2,3,2] return 3 as soon as its second occurrence arrives. Assuming "
             "hashable IDs, test membership before insertion. The set holds exactly the prior "
             "IDs, so the first hit must be the first repeat.",
             "Expected O(n) time and O(n) space. Scanning a list would take quadratic time but "
             "avoid hashing. Empty and all-unique inputs return None at EOF. [0,0] returns 0."),
        ],
    ),
    InterviewType.BEHAVIOURAL: (
        "Describe a disagreement at work. What did you personally do?",
        "What was the outcome, and what would you change?",
        [
            ("We disagreed about something and the team resolved it.",
             "It was fine and I would do the same."),
            ("My teammate wanted a release and I wanted more tests. I asked for a meeting.",
             "We agreed to wait. I learned to communicate."),
            ("Sales needed a launch before a demo but support feared losing orders. I proposed "
             "postponing, then listened to sales and offered a small rollout behind a flag.",
             "We delivered the demo with zero failed test orders, although we had only ten "
             "test users. On the next release I agreed rollback criteria upfront and we "
             "caught an error before expanding to the rest of the team."),
        ],
    ),
}


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("RUN_FEEDBACK_CALIBRATION") != "1", reason="Opt-in model evaluation")
@pytest.mark.parametrize("topic", list(InterviewType))
async def test_rubric_repeatability(topic):
    settings = get_settings()
    assert settings.openai_api_key, "Configure an explicit API key for calibration"
    q1, q2, samples = EXAMPLES[topic]
    averages = []
    async with aclosing(OpenAILLMProvider()) as provider:
        for a1, a2 in samples:
            messages = [
                {"role": role, "content": content, "id": index + 1}
                for index, (role, content) in enumerate((
                    ("assistant", q1), ("user", a1), ("assistant", q2), ("user", a2),
                ))
            ]
            samples_by_criterion = []
            for _ in range(3):
                async with asyncio.timeout(85):
                    raw = await provider.review_interview(evaluation_request(topic, messages))
                report = verified_report(topic, messages, raw, provider.model)
                assert report["overall_eligible"], report
                samples_by_criterion.append([row["score"] for row in report["ratings"]])
            print(topic, samples_by_criterion)
            for column in zip(*samples_by_criterion, strict=True):
                ranked = [score for score in column if score is not None]
                assert not ranked or (len(ranked) == 3 and max(ranked) - min(ranked) <= 1)
            averages.append(mean(score for row in samples_by_criterion
                                 for score in row if score is not None))
    assert averages[0] < averages[1] < averages[2], averages
