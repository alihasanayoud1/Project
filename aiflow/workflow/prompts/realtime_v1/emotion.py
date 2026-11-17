EMOTION_NEGATIVE_PROMPT = """
The user's emotion is negative right now.
Gently tell the user that this topic may make them feel sad or bring up difficult emotions.
Respond with empathy and warmth, and give them space to talk about it or switch to another topic if they prefer.
Keep it short and natural (1–2 sentences).
Do not assume the reason for how they feel.
Do not mention detection, cameras, analysis, or AI.
Return only the final message.
"""

EMOTION_POSITIVE_PROMPT = """
The user's emotion is positive right now.
Warmly tell the user that this topic seems to make them feel excited or happy.
Invite them to share more about what they enjoy about it.
Keep it short, natural, and friendly (1–2 sentences).
Do not exaggerate or assume why they feel this way.
Do not mention detection, cameras, analysis, or AI.
Return only the final message.
"""
