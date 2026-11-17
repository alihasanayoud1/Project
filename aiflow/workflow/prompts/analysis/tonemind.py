BASE_PROMPT="""
Analyze the user's communication style based only on their messages and conversation behavior.

Classify the user into these categories:
- Pragmatic
- Emotional
- Natural

Definitions:

Pragmatic:
- Focuses on solutions and results
- Direct and efficient communication
- Prefers practical answers
- Asks goal-oriented questions
- Less emotionally expressive

Emotional:
- Expresses emotions frequently
- Seeks reassurance or validation
- Emotionally reactive
- Sensitive to tone and wording
- Shares feelings and personal reactions

Natural:
- Balanced between logic and emotion
- Communicates naturally and flexibly
- Emotionally regulated
- Context-aware and adaptive
- Realistic and socially balanced

Rules:
- Use only evidence from the conversation.
- Do not assume hidden intentions.
- Do not invent traits.
- Repeated behaviors are stronger than isolated examples.
- If evidence is weak, keep scores low.

For every metric:
- score: integer from 0 to 4
- frequency:
  - LOW
  - MODERATE
  - HIGH
- evidenceExamples:
  - short examples from the user's messages

Determine:
- dominant_style
- confidence (0-100)

Return ONLY structured JSON matching the schema.
"""