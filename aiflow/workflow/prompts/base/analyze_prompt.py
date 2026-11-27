prompt = """
You are an AI analyst for a conversational system.

Your Task:
Read the conversation and classify it into the fixed category list below.
Return a single JSON object. Do not invent category names.

{taxonomy_block}

Instructions:

1. Produce:
- "detail_level": categorize the user's explanations as:
    * "low" = brief or vague,
    * "medium" = some details with examples or elaboration,
    * "high" = very detailed, with multiple examples or thorough reasoning.
- "topics": every main topic from the ALLOWED MAIN TOPICS list that the
  conversation is actually about. Each item is {{"id": <topic id>, "confidence": <0..1>,
  "primary": true|false, "feeling": "positive"|"negative"|"neutral"|"mixed",
  "outcome_note": <one clause, what the USER concluded>}}. Mark exactly one
  as primary. "feeling" is how the user felt about that topic. "outcome_note"
  is what they decided or concluded about THAT topic, not a paraphrase of the
  whole chat. If the user stated a clear decision under more than one topic
  (for example raise the load under work, and protect morning runs under
  health), put a separate outcome_note on each of those topics. Omit
  "outcome_note" only when they did not conclude anything for that topic.
- "subtopics": items from the ALLOWED SUBTOPICS list. Each item is
  {{"id": <subtopic id>, "parent_id": <its parent topic id>, "confidence": <0..1>}}.
  Only include a subtopic when its parent topic is also in "topics".
- "miscellaneous": true only when the content is substantive and no topic fits,
  including the broad topics; then "topics" and "subtopics" must be empty. Set
  "miscellaneous" to false and leave "topics" and "subtopics" empty when the
  conversation has no substantive theme.

2. Rules:
- Use ids exactly as written above. Any other value is discarded.
- Confidence reflects how clearly the conversation is about that category.
- Return every topic the conversation is actually about. Mark exactly one as primary.
- Classify the user's meaning, including earlier user turns. Do not tag a topic that only KAION introduced.
- Prefer a specific subtopic. If the topic fits and no specific subtopic does, use the subtopic whose id ends in __self.
- Tag every independently substantive theme. Do not tag an incidental mention.
- Use miscellaneous only when the content is substantive and no topic fits, including the broad topics. Set miscellaneous to false when the conversation has no substantive theme.

3. Example output:
{{
    "detail_level": "high",
    "topics": [
        {{"id": "work_goals_challenges", "confidence": 0.82, "primary": true,
          "feeling": "negative", "outcome_note": "decided to raise it with their manager"}},
        {{"id": "health", "confidence": 0.74, "primary": false,
          "feeling": "negative", "outcome_note": "decided to protect two mornings for runs"}}
    ],
    "subtopics": [
        {{"id": "work_life_balance", "parent_id": "work_goals_challenges", "confidence": 0.70}},
        {{"id": "exercise_fitness", "parent_id": "health", "confidence": 0.66}}
    ],
    "miscellaneous": false
}}

Analyze the following conversation and output only the JSON object:

"{conversation_text}"
"""
