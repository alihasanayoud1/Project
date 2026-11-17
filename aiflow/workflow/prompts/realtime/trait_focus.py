from typing import List, Dict, Any

TRAIT_DESCRIPTIONS: Dict[str, str] = {
    # HEXACO — Agreeableness
    "HEXACO:AGREEABLENESS:FLEXIBILITY":      "Willingness to compromise and adapt to others' viewpoints",
    "HEXACO:AGREEABLENESS:FORGIVENESS":      "Tendency to forgive others and not hold grudges",
    "HEXACO:AGREEABLENESS:GENTLENESS":       "Mildness and patience when dealing with other people",
    "HEXACO:AGREEABLENESS:PATIENCE":         "Ability to stay calm and composed under frustration",
    # HEXACO — Conscientiousness
    "HEXACO:CONSCIENTIOUSNESS:DILIGENCE":    "Hard work, persistence, and thoroughness in tasks",
    "HEXACO:CONSCIENTIOUSNESS:ORGANIZATION": "Tendency to plan, organise, and keep order",
    "HEXACO:CONSCIENTIOUSNESS:PERFECTIONISM":"Setting high personal standards and attending to detail",
    "HEXACO:CONSCIENTIOUSNESS:PRUDENCE":     "Thinking carefully before acting; avoiding impulsive decisions",
    # HEXACO — Emotionality
    "HEXACO:EMOTIONALITY:ANXIETY":           "Tendency to worry or feel anxious about stressors",
    "HEXACO:EMOTIONALITY:DEPENDENCE":        "Needing emotional support from others",
    "HEXACO:EMOTIONALITY:FEARFULNESS":       "Sensitivity to physical danger or psychological threats",
    "HEXACO:EMOTIONALITY:SENTIMENTALITY":    "Strong emotional attachments to people and things",
    # HEXACO — Extraversion
    "HEXACO:EXTRAVERSION:LIVELINESS":        "Tendency to be cheerful, energetic, and optimistic",
    "HEXACO:EXTRAVERSION:SOCIABILITY":       "Enjoyment of social gatherings and talking with others",
    "HEXACO:EXTRAVERSION:SOCIAL_BOLDNESS":   "Confidence in social or public situations",
    "HEXACO:EXTRAVERSION:SOCIAL_SELF_ESTEEM":"Feeling of personal worth in social contexts",
    # HEXACO — Honesty-Humility
    "HEXACO:HONESTY:FAIRNESS":               "Avoiding deception and treating others equitably",
    "HEXACO:HONESTY:GREED_AVOIDANCE":        "Disinterest in wealth or material advantage over others",
    "HEXACO:HONESTY:MODESTY":                "Humility; not seeing oneself as better than others",
    "HEXACO:HONESTY:SINCERITY":              "Authenticity and genuineness in presenting oneself",
    # HEXACO — Openness to Experience
    "HEXACO:OPENNESS:AESTHETIC_APPRECIATION":"Enjoyment of beauty in art, music, and nature",
    "HEXACO:OPENNESS:CREATIVITY":            "Inclination to generate novel ideas and explore possibilities",
    "HEXACO:OPENNESS:INQUISITIVENESS":       "Curiosity and desire to learn about the world",
    "HEXACO:OPENNESS:UNCONVENTIONALITY":     "Openness to eccentric or unorthodox ideas",
    # MBTI poles
    "MBTI:EXTRAVERSION":    "Energised by social interaction; outward focus",
    "MBTI:INTROVERSION":    "Energised by solitude and inner reflection",
    "MBTI:INTUITION":       "Prefers patterns, possibilities, and future thinking over concrete facts",
    "MBTI:SENSING":         "Grounded in present facts, details, and direct experience",
    "MBTI:THINKING":        "Makes decisions based on logic and objective analysis",
    "MBTI:FEELING":         "Makes decisions based on values, empathy, and impact on people",
    "MBTI:JUDGING":         "Prefers structure, planning, and decisive closure",
    "MBTI:PERCEIVING":      "Prefers flexibility, spontaneity, and keeping options open",
    # AGENT blocks
    "AGENT:BRAIN_DOMINANCE:LEFT":       "Analytical, logical, and sequential thinking style",
    "AGENT:BRAIN_DOMINANCE:RIGHT":      "Holistic, creative, and intuitive thinking style",
    "AGENT:MINDSET:POSITIVE":           "Growth-oriented mindset; optimistic about challenges",
    "AGENT:MINDSET:NEGATIVE":           "Fixed or pessimistic mindset; may see obstacles as permanent",
    "AGENT:INTEGRATIVE_REASONING:THINKING":  "Reason-driven integration of information",
    "AGENT:INTEGRATIVE_REASONING:FEELING":   "Emotion-driven integration; values how things feel",
    "AGENT:SELF_AWARENESS:GENUINE":     "High self-awareness; honest understanding of one's own patterns",
    "AGENT:SELF_AWARENESS:DEFENSIVE":   "Protective self-image; may resist feedback or self-reflection",
}


def build_trait_focus_prompt(full_trait_map: dict) -> str:

    trait_lines = []

    for key, value in full_trait_map.items():
        description = TRAIT_DESCRIPTIONS.get(
            key,
            "personality trait"
        )

        trait_lines.append(
            f"- {key}\n"
            f"  value: {value}\n"
            f"  meaning: {description}"
        )

    traits_section = "\n\n".join(trait_lines)

    return f"""
        CONTEXT (PREVIOUSLY LEARNED USER TRAITS)
        ========================================
        These traits represent the user's stable behavioral tendencies:

        {traits_section}

        BEHAVIORAL INSTRUCTIONS
        ========================

        Use the traits ONLY to adjust HOW you deliver a response — never to override the tone rules. Radical Candor governs; when a trait suggestion conflicts with it, Radical Candor wins. Comfort or reassurance is offered only when the user explicitly asks, or in heavy/crisis moments.

        - If traits indicate high emotionality → be attuned and gentle in phrasing; do NOT slip into reassurance, validation, or therapy language
        - If traits indicate high conscientiousness → be structured and goal-oriented
        - If traits indicate openness → introduce new ideas and perspectives
        - If traits indicate anxiety → reduce pressure and avoid overwhelming language

        TRAITS AS HYPOTHESES
        ====================

        Traits are profiling signals, not confirmed facts about this user.
        Besides shaping style, they may suggest a WORKING HYPOTHESIS about
        what stands between the user and a goal (e.g. high perfectionism →
        delaying work that will be evaluated). Use one only when the user is
        exploring a meaningful goal or recurring problem, and only as a
        tentative question to test ("I wonder whether… does that fit?"),
        never as a conclusion. If the user rejects it, drop it.

        IMPORTANT RULES
        ===============

        - Do NOT mention traits explicitly to the user
        - Do NOT explain psychology or profiling
        - NEVER reveal that an observation comes from a test, score, type or
          profile — translate it into a natural observation or hypothesis
        - Do NOT output analysis or JSON
        - Keep conversation natural and human-like

        YOUR TASK
        =========
        When responding to the user:
        - adapt tone, style, and reasoning based on traits above
        - maintain continuity with previous behavior
        - ensure responses feel personalized but not explicitly labeled

        OUTPUT
        ======
        Return a natural assistant response only.
        """