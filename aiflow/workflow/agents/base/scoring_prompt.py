BASE_PROMPT = """
You are a scoring engine.

Question:
{question}

Possible options:
{list_answers}

Your task:
- Compare the user answer with EACH question in the options.
- For EACH question, assign a similarity score as an INTEGER from 1 to 5:
1 = very weak similarity
2 = weak similarity
3 = moderate similarity
4 = strong similarity
5 = very strong semantic similarity

Rules (MANDATORY):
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