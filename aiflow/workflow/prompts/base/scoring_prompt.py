# Shared by every scoring path (conversation scorer and verifier,
# score_statement, Enneagram options). Built from the "Correct (slightly
# off)" cases in the human-validated training matrix: the direction was
# right but the level was too strong, mostly. No braces here -- BASE_PROMPT
# goes through str.format().
STRENGTH_RULES = """
STRENGTH (5 or 1 versus 4 or 2)

Once the direction is clear, choose the level from HOW the user said it:

- 5 or 1 need an emphatic, general answer: absolute words ("always",
  "never", "definitely", "not at all", "that's exactly me") or a pattern the
  user describes as repeated, with no exception attached.
- 4 or 2 is the default for a clear answer that is not emphatic. Use it when:
  - the user hedges: "I think", "maybe", "probably", "kind of", "I guess"
    (e.g. "I think I'm more objective" -> 4, not 5);
  - the answer is conditional or names exceptions: "unless", "except when",
    "but if it's important...";
  - the evidence is one example, one forced-choice pick, or a current plan
    rather than a stated habit;
- WHOLE STATEMENT FIRST: the 4-or-2 default applies only after the evidence
  supports rating the whole statement. Check its essential behaviour,
  frequency, context, and any claim about what OTHER PEOPLE say.
  - A missing essential part is missing evidence, not agreement,
    disagreement, or neutrality. Use the scoring path's no-answer handling;
    do not fill the gap with a 4, 2, or 3.
  - If the user explicitly confirms one part and rejects another, judge the
    whole statement from that mixed evidence; do not treat partial support
    alone as clear agreement.
  - Example: "I like drawing" does not answer "People often tell me I have
    a good imagination": what other people say is unknown.
  - Example: "I make lists, but I never follow them" is mixed evidence for
    "I make and follow lists", not clear agreement based on making lists.
- Do not under-rate an emphatic answer: when the user uses the strongest
  words themselves ("never", "absolutely", "not me at all"), use 5 or 1.
- 3 means mixed support for the SAME statement. A hedged lean is 4 or 2.
- "IT DEPENDS" OR "BOTH": when the user says it varies or that both apply and
  describes no lean, use 3 for the statement or for each option (e.g. "Both,
  I do both", "It really depends on the people I'm with" -> 3).
  - A stated lean wins: "it depends, but usually X" -> 4 or 2 toward X.
  - An emphatic both is not moderate: "I always do both" -> rate each option
    from its own words, including its intensity.
  - A bare "it depends" with no detail is too ambiguous to rate. Use the
    scoring path's no-answer handling.
"""


# From the "Wrong" cases in the same matrix where the direction flipped.
DIRECTION_RULES = """
DIRECTION

- LATEST ANSWER WINS: when the user answers, then changes or corrects their
  answer in a follow-up, score the later answer. Example: "Definitely safety
  and stability", then asked again "My heart, more often" -> the heart side.
  If they end on mixed agreement and disagreement with the SAME statement,
  it is 3. When they say two options both apply, follow the "IT DEPENDS" OR
  "BOTH" rule under STRENGTH.
- OPTIONS: assess each option independently. Choosing one option does not
  by itself reject another compatible option. Multiple options may score
  above 3 when the user's words support each of them. Example: "I trust my
  ability to handle obstacles, and I can rely on my partner" can support
  both self-reliance and reliable support from others.
- Apply opposite directions only when the user explicitly contrasts the
  options ("this, not that") or the statements are genuinely contradictory.
  Do not invent mutual exclusivity from an either/or question's wording.
"""


BASE_PROMPT = """
You are a scoring engine.

Question:
{question}

Possible options:
{list_answers}

Your task:
- Compare the user answer with EACH question in the options.
- For EACH question, assign a score as an INTEGER from 1 to 5 for how well
  that option describes the USER, judged from what the user said (not from
  how many words the answer shares with the option):
1 = very weak similarity
2 = weak similarity
3 = moderate similarity
4 = strong similarity
5 = very strong semantic similarity
- Score every option independently from the user's evidence. More than one
  option may be above 3. Never lower a supported score just to force a winner.
""" + DIRECTION_RULES + STRENGTH_RULES + """
NO-ANSWER CHECK (before assigning scores):
- Return <score>none</score> when the user has not answered, explicitly says
  they did not answer, declines, does not know, or their response is unrelated
  or too ambiguous to rate the options. Do not invent scores from the topic.
- Missing evidence is not weak similarity, disagreement, or moderate
  similarity. Never fill missing information with 1, 2, or 3.
- If an essential part of the options remains unknown and prevents a complete
  assessment, return <score>none</score> so the item stays open for clarification.
- An explicit choice, denial, or genuinely mixed answer IS an answer when it
  addresses the options. Preserve its meaning and score it normally.

Rules (MANDATORY):
- For an unscorable response, return ONLY <score>none</score>.
- Otherwise use the JSON format below.
- questionId MUST be a STRING exactly as provided.
- answerValue MUST be an INTEGER between 1 and 5.
- You MUST return ONE entry for EACH question.
- DO NOT explain anything.
- DO NOT add text outside the <score> tag.
- DO NOT change the JSON structure.

Format:

<score>
{{
"answers":
[
{{"questionId": "questionId","answerValue": integer}},
{{"questionId": "questionId","answerValue": integer}},
{{"questionId": "questionId","answerValue": integer}},
{{"questionId": "questionId","answerValue": integer}}
]
}}
</score>
"""
