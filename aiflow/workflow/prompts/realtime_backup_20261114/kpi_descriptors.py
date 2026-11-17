"""KPI & NPS descriptor content (the "scientific foundation").

This module is PURE DATA copied verbatim from the source document
"KPIs 5 levels descriptions". It contains no logic and performs no scoring.

Each KPI is a bipolar 0-100 axis split into 5 bands. Band 3 (41-60) is the
healthy "flexible zone" / golden middle. Every band carries the label,
description, and "Neuro Boost" tip exactly as written in the source.

Scope note: 5 KPIs are included here
(bilateral_brain_functioning, integrative_reasoning, grounded_mindset,
evolving_awareness, and movement_rest —  "Fit Body" / Movement &
Rest dimension). Fit Brain remains EXCLUDED for now because the system does not
yet store or receive its values. The movement_rest axis runs Sedentary ->
Fit Body (healthy middle) -> Fatigued.

NPS tier naming: the source document offered three naming schemes (titles /
mountains / belts) and asked for a decision. We use the "titles" scheme as the
primary name; the mountain name is kept as optional metadata. The source was
inconsistent for the middle tier ("Performer" vs "Achiever") — resolved to
"Achiever" per the document's detailed NPS section.
"""

# KPI band thresholds (shared by every bipolar KPI axis).
KPI_BAND_RANGES = {
    1: (0, 15),
    2: (16, 40),
    3: (41, 60),   # flexible zone / golden middle (the healthy target)
    4: (61, 85),
    5: (86, 100),
}

# The band number that represents the healthy "flexible zone".
FLEXIBLE_BAND = 3

KPI_BANDS = {
    "bilateral_brain_functioning": {
        1: {
            "range": (0, 15),
            "label": "Strong Left Hemisphere Preference",
            "description": (
                "Your thinking is strongly oriented toward structure, precision, "
                "language, rules, and sequential processing. While these strengths "
                "support accuracy and consistency, relying on them too heavily may "
                "reduce cognitive flexibility, limit pattern recognition, and make "
                "it harder to adapt when situations require broader perspectives or "
                "unconventional solutions."
            ),
            "neuro_boost": (
                "Spend at least 15 minutes a day training your less dominant "
                "cognitive functions through brain games that challenge "
                "visual-spatial processing, pattern recognition, cognitive "
                "flexibility, and divided attention. Complement this with "
                "activities that have no single correct answer, such as drawing, "
                "improvisation, or brainstorming multiple solutions before choosing "
                "one."
            ),
        },
        2: {
            "range": (16, 40),
            "label": "Moderate Left Hemisphere Preference",
            "description": (
                "You generally prefer structured and systematic thinking, yet you "
                "can also engage broader cognitive processes when the situation "
                "requires them. However, your default strategy may still be more "
                "comfortable than it is effective in unfamiliar or rapidly changing "
                "environments."
            ),
            "neuro_boost": (
                "Continue strengthening your cognitive flexibility by alternating "
                "between analytical and creative challenges. Prioritize brain games "
                "that require rapid task switching, visual reasoning, memory, and "
                "attention, while regularly exposing yourself to unfamiliar "
                "experiences and learning methods."
            ),
        },
        3: {
            "range": (41, 60),
            "label": "Balanced Left–Right Integration",
            "description": (
                "You demonstrate a healthy balance across complementary cognitive "
                "functions. You can shift between different thinking strategies "
                "depending on the demands of the situation, making you more "
                "adaptable, resilient, and effective in both familiar and "
                "unfamiliar environments."
            ),
            "neuro_boost": (
                "Protect your advantage by training consistently rather than "
                "intensively. Rotate through different brain games to stimulate all "
                "major cognitive domains, keep learning new skills, stay physically "
                "active, and continue seeking experiences that challenge your usual "
                "ways of thinking."
            ),
        },
        4: {
            "range": (61, 85),
            "label": "Moderate Right Hemisphere Preference",
            "description": (
                "Your thinking naturally favors pattern recognition, imagination, "
                "context, and flexible associations. While these qualities support "
                "innovation and adaptability, you may occasionally overlook "
                "structure, precision, or the disciplined evaluation of information."
            ),
            "neuro_boost": (
                "Strengthen your less dominant cognitive functions through brain "
                "games focused on planning, sequencing, working memory, sustained "
                "attention, and processing speed. Build routines that encourage "
                "breaking complex goals into smaller, measurable steps before "
                "acting."
            ),
        },
        5: {
            "range": (86, 100),
            "label": "Strong Right Hemisphere Preference",
            "description": (
                "Your thinking is predominantly driven by broad associations, "
                "imagination, context, and spontaneous insights. Although this can "
                "be a powerful source of creativity, relying on it too often may "
                "reduce consistency, organization, and the ability to evaluate "
                "information systematically."
            ),
            "neuro_boost": (
                "Dedicate daily time to brain games that challenge executive "
                "functions, including planning, inhibition, working memory, "
                "attention, and logical reasoning. Pair this with structured habits "
                "such as planning your day, prioritizing tasks, and evaluating "
                "decisions against objective evidence before taking action."
            ),
        },
    },
    "integrative_reasoning": {
        1: {
            "range": (0, 15),
            "label": "Strong Analytical Preference",
            "description": (
                "Your decisions are primarily guided by logic, evidence, "
                "objectivity, and consistency. While this helps you remain focused "
                "and impartial, it may reduce your sensitivity to emotions, "
                "relationships, values, and the human factors that influence every "
                "decision."
            ),
            "neuro_boost": (
                "Before making important decisions, intentionally ask yourself how "
                "your choice will affect other people, not just the outcome. "
                "Strengthen emotional awareness through reflection, "
                "perspective-taking, and brain games that challenge social "
                "cognition, cognitive flexibility, and emotional regulation."
            ),
        },
        2: {
            "range": (16, 40),
            "label": "Moderate Analytical Preference",
            "description": (
                "You generally rely on logic and evidence while remaining open to "
                "emotional and interpersonal information when it adds value. "
                "However, you may still default to analysis before considering "
                "intuition, relationships, or personal values."
            ),
            "neuro_boost": (
                "Continue broadening your decision-making by consciously "
                "integrating emotional and social information alongside objective "
                "evidence. Regular brain games that strengthen cognitive "
                "flexibility, working memory, and emotional recognition will "
                "further improve this balance."
            ),
        },
        3: {
            "range": (41, 60),
            "label": "Integrative Reasoning",
            "description": (
                "You effectively integrate rational analysis with emotional "
                "awareness. You are able to evaluate facts, understand people, and "
                "consider long-term consequences without allowing either logic or "
                "emotion to dominate your decisions."
            ),
            "neuro_boost": (
                "Maintain this balance by continuing to challenge both your "
                "analytical and emotional capacities. Rotate through brain games "
                "targeting multiple cognitive domains, seek diverse perspectives, "
                "and regularly reflect on both the quality and impact of your "
                "decisions."
            ),
        },
        4: {
            "range": (61, 85),
            "label": "Moderate Emotional Preference",
            "description": (
                "You naturally consider emotions, relationships, values, and "
                "personal meaning when making decisions. While this supports "
                "empathy and collaboration, you may occasionally give less weight "
                "to objective evidence or systematic analysis."
            ),
            "neuro_boost": (
                "Strengthen your analytical discipline by validating assumptions "
                "with data, defining clear decision criteria, and using brain games "
                "that improve reasoning, attention, planning, and cognitive "
                "control."
            ),
        },
        5: {
            "range": (86, 100),
            "label": "Strong Emotional Preference",
            "description": (
                "Your decisions are predominantly influenced by emotions, "
                "intuition, relationships, and personal values. These strengths "
                "help you connect deeply with others, but they may also increase "
                "the likelihood of biased judgments, impulsive choices, or "
                "overlooking objective evidence."
            ),
            "neuro_boost": (
                "Build stronger decision-making balance by introducing structured "
                "reflection before acting. Practice separating facts from "
                "interpretations, use evidence to validate your conclusions, and "
                "regularly train executive functions through brain games that "
                "strengthen reasoning, attention, and self-control."
            ),
        },
    },
    "grounded_mindset": {
        1: {
            "range": (0, 15),
            "label": "Strong Pessimistic Preference",
            "description": (
                "You tend to focus on risks, obstacles, and what could go wrong. "
                "While this helps you anticipate problems and prepare for "
                "uncertainty, it may also reduce confidence, limit initiative, and "
                "cause you to overlook opportunities or underestimate your ability "
                "to succeed."
            ),
            "neuro_boost": (
                "Train your brain to evaluate opportunities alongside risks. Before "
                "dismissing an idea, identify at least three potential benefits and "
                "one concrete action you could take. Complement this with brain "
                "games that strengthen cognitive flexibility, problem-solving, and "
                "decision-making under changing conditions."
            ),
        },
        2: {
            "range": (16, 40),
            "label": "Moderate Pessimistic Preference",
            "description": (
                "You generally approach situations with caution and realistic "
                "expectations. Although this helps you avoid unnecessary mistakes, "
                "you may sometimes underestimate positive outcomes or hesitate "
                "longer than necessary before taking action."
            ),
            "neuro_boost": (
                "Practice balancing risk assessment with opportunity recognition. "
                "Make it a habit to evaluate both the potential costs and the "
                "potential gains before making decisions, while continuing to "
                "strengthen cognitive flexibility through regular brain games."
            ),
        },
        3: {
            "range": (41, 60),
            "label": "Grounded Mindset",
            "description": (
                "You evaluate situations with a balanced perspective, recognizing "
                "both opportunities and risks without being driven by excessive "
                "optimism or unnecessary pessimism. This allows you to make "
                "realistic, informed decisions while remaining adaptable and "
                "resilient."
            ),
            "neuro_boost": (
                "Maintain your balanced mindset by regularly challenging your "
                "assumptions, seeking objective feedback, and exposing yourself to "
                "new experiences. Continue training across multiple cognitive "
                "domains with brain games to preserve your adaptability and "
                "decision-making accuracy."
            ),
        },
        4: {
            "range": (61, 85),
            "label": "Moderate Overoptimistic Preference",
            "description": (
                "You naturally focus on possibilities, opportunities, and positive "
                "outcomes. While this encourages initiative and resilience, you may "
                "occasionally underestimate risks, overlook constraints, or assume "
                "that things will work out without sufficient preparation."
            ),
            "neuro_boost": (
                "Strengthen your decision-making by deliberately identifying "
                "potential obstacles before taking action. Pair your optimism with "
                "structured planning and regularly train executive functions, "
                "attention, and reasoning through brain games."
            ),
        },
        5: {
            "range": (86, 100),
            "label": "Strong Overoptimistic Preference",
            "description": (
                "You strongly expect positive outcomes and often see opportunities "
                "where others see limitations. Although this mindset can inspire "
                "confidence and innovation, it may also lead to unrealistic "
                "expectations, insufficient preparation, or underestimating "
                "potential risks and consequences."
            ),
            "neuro_boost": (
                "Improve your cognitive balance by developing habits of "
                "evidence-based planning. Before making important decisions, "
                "identify possible risks, alternative scenarios, and contingency "
                "plans. Complement this with brain games that strengthen planning, "
                "reasoning, attention, and cognitive control."
            ),
        },
    },
    "evolving_awareness": {
        1: {
            "range": (0, 15),
            "label": "Strong Autopilot Preference",
            "description": (
                "You rely heavily on habits, routines, and automatic reactions. "
                "While this conserves mental energy and creates efficiency, it may "
                "also prevent you from noticing how your thoughts, emotions, and "
                "behaviors influence your relationships, decisions, and "
                "opportunities for growth."
            ),
            "neuro_boost": (
                "Interrupt your routines with small, intentional changes every day. "
                "Before reacting, pause and ask yourself, \"Is this response "
                "serving me and the people around me?\" Complement this with brain "
                "games that strengthen attention, cognitive flexibility, and "
                "self-control."
            ),
        },
        2: {
            "range": (16, 40),
            "label": "Moderate Autopilot Preference",
            "description": (
                "You are capable of acting consciously, but familiar routines and "
                "habits still guide many of your decisions and interactions. "
                "Although this provides stability, you may occasionally miss "
                "opportunities to intentionally improve your behaviors, "
                "communication, and relationships."
            ),
            "neuro_boost": (
                "Increase the number of conscious choices you make each day. "
                "Reflect on one interaction daily and identify one behavior you "
                "would intentionally repeat or improve. Continue strengthening "
                "executive functions through regular brain games."
            ),
        },
        3: {
            "range": (41, 60),
            "label": "Actionable Awareness",
            "description": (
                "You consistently transform awareness into action. You notice your "
                "thoughts, emotions, habits, and behaviors, reflect on them "
                "objectively, and intentionally translate your insights into "
                "meaningful change. This enables continuous growth, healthier "
                "relationships, better decisions, and stronger neuroplasticity."
            ),
            "neuro_boost": (
                "Maintain your momentum by consistently turning insights into "
                "action. Continue seeking feedback, experimenting with new "
                "behaviors, strengthening your relationships through intentional "
                "communication, and challenging your brain with varied experiences "
                "and brain games."
            ),
        },
        4: {
            "range": (61, 85),
            "label": "Moderate Pseudo Awareness Preference",
            "description": (
                "You actively seek knowledge and self-understanding, but you do not "
                "always translate your insights into consistent behavior. Although "
                "your awareness continues to grow, the gap between knowing and "
                "doing may slow your personal development and limit positive change "
                "in your relationships."
            ),
            "neuro_boost": (
                "For every meaningful insight, commit to one concrete action within "
                "24 hours. Focus less on consuming information and more on "
                "practicing new behaviors—especially in your daily interactions "
                "with others. Reinforce these changes through regular brain games."
            ),
        },
        5: {
            "range": (86, 100),
            "label": "Strong Pseudo Awareness Preference",
            "description": (
                "You possess substantial knowledge about yourself, relationships, "
                "and personal development, yet much of it remains theoretical "
                "rather than behavioral. You understand what should change, but "
                "your actions do not consistently reflect your understanding. As a "
                "result, your relationships, habits, and life outcomes often remain "
                "unchanged despite your growing knowledge."
            ),
            "neuro_boost": (
                "Shift your focus from learning to implementation. Turn every "
                "important insight into a measurable action, practice one new "
                "behavior until it becomes a habit, intentionally apply what you "
                "learn in your relationships, and strengthen your executive "
                "functions through consistent brain games."
            ),
        },
    },
    "movement_rest": {
        1: {
            "range": (0, 15),
            "label": "Strong Sedentary",
            "description": (
                "Your lifestyle is characterized by prolonged sitting, limited "
                "physical activity, and insufficient attention to nutrition. While "
                "this may feel comfortable or efficient, it reduces physical "
                "capacity, lowers energy levels, and limits the release of BDNF "
                "(Brain-Derived Neurotrophic Factor)—a protein that supports the "
                "growth, survival, and strengthening of neurons. As a result, your "
                "brain becomes less responsive to learning, adaptation, and "
                "neuroplastic change."
            ),
            "neuro_boost": (
                "Build a healthier biological foundation for your brain. Move more "
                "throughout the day, gradually introduce aerobic and strength "
                "training, prioritize 7–9 hours of quality sleep, and fuel your "
                "brain with whole, nutrient-dense foods. Combine these habits with "
                "regular brain games to maximize neuroplasticity."
            ),
        },
        2: {
            "range": (16, 40),
            "label": "Moderate Sedentary",
            "description": (
                "You engage in some physical activity, but your body still receives "
                "less movement, recovery, or nutritional support than it needs for "
                "optimal brain and physical performance. This may limit BDNF "
                "production and reduce your brain's capacity to build and strengthen "
                "neural connections."
            ),
            "neuro_boost": (
                "Increase daily movement, improve sleep consistency, and adopt "
                "eating habits that support brain health, such as prioritizing "
                "vegetables, healthy fats, lean protein, and adequate hydration. "
                "Reinforce these biological changes with regular brain games."
            ),
        },
        3: {
            "range": (41, 60),
            "label": "Fit Body",
            "description": (
                "Your body receives a healthy balance of movement, exercise, "
                "recovery, and nutrition. These habits stimulate the release of "
                "BDNF (Brain-Derived Neurotrophic Factor)—often called the brain's "
                "\"growth fertilizer\"—which promotes the growth, survival, and "
                "strengthening of neurons and the neural connections responsible "
                "for learning, memory, and neuroplasticity."
            ),
            "neuro_boost": (
                "Maintain your progress by balancing cardiovascular fitness, "
                "strength, mobility, restorative sleep, and brain-supportive "
                "nutrition. Continue challenging both your body and your brain "
                "through regular exercise, brain games, and lifelong healthy habits."
            ),
        },
        4: {
            "range": (61, 85),
            "label": "Moderate Fatigued",
            "description": (
                "You are physically active and committed to performance, but your "
                "body may not be recovering or refueling sufficiently. Persistent "
                "fatigue, inadequate sleep, poor nutrition, or excessive training "
                "can reduce BDNF production and limit your brain's ability to "
                "recover, adapt, and consolidate learning."
            ),
            "neuro_boost": (
                "Treat recovery and nutrition as part of your training. Improve "
                "sleep quality, eat enough to support recovery, manage stress, "
                "schedule recovery days, and complement physical exercise with "
                "brain games that stimulate cognition without adding unnecessary "
                "physical strain."
            ),
        },
        5: {
            "range": (86, 100),
            "label": "Strong Fatigued",
            "description": (
                "Your body shows signs of chronic fatigue, overtraining, "
                "insufficient recovery, poor nutrition, or prolonged physical "
                "stress. Although high effort may feel productive, inadequate "
                "sleep, nutrition, and recovery disrupt the biological "
                "processes—including healthy BDNF regulation—that support learning, "
                "resilience, and long-term neuroplasticity."
            ),
            "neuro_boost": (
                "Make recovery your priority. Restore healthy sleep, nourish your "
                "body with balanced, nutrient-rich meals, reduce excessive physical "
                "load, and rebuild your energy gradually. Once your biological "
                "foundation improves, combine regular movement with brain games to "
                "restore healthy BDNF levels and optimize neuroplasticity."
            ),
        },
    },
}

# NPS overall score: 5 tiers (not a left/right axis). "name" is the primary
# (titles) scheme; "mountain" is kept as optional metadata for a later switch.
NPS_TIERS = {
    1: {
        "range": (0, 20),
        "name": "Explorer",
        "mountain": "Mont Blanc",
        "description": (
            "Every journey begins with a first step. You are laying the "
            "foundations for neuroplasticity by becoming aware of your current "
            "habits, strengths, and opportunities for growth. Small, consistent "
            "actions will begin reshaping your brain and preparing you for greater "
            "cognitive flexibility."
        ),
        "focus": (
            "Build awareness, establish healthy habits, and create momentum through "
            "small daily improvements."
        ),
    },
    2: {
        "range": (21, 40),
        "name": "Builder",
        "mountain": "Kilimanjaro",
        "description": (
            "You have moved beyond awareness and are actively building new neural "
            "pathways. Positive habits are becoming more consistent, and your brain "
            "is gradually becoming more adaptable. While progress is evident, "
            "sustained practice and repetition are essential to make these changes "
            "permanent."
        ),
        "focus": (
            "Strengthen consistency, embrace new experiences, and reinforce healthy "
            "habits through deliberate practice."
        ),
    },
    3: {
        "range": (41, 60),
        "name": "Achiever",
        "mountain": "Aconcagua",
        "description": (
            "Your brain is becoming increasingly adaptable and resilient. You "
            "intentionally challenge yourself, integrate new ways of thinking, and "
            "translate knowledge into meaningful action. Neuroplasticity is no "
            "longer accidental—it is becoming part of your lifestyle."
        ),
        "focus": (
            "Expand your comfort zone, maintain cognitive challenge, and continue "
            "integrating healthy body and brain habits."
        ),
    },
    4: {
        "range": (61, 80),
        "name": "Expert",
        "mountain": "K2",
        "description": (
            "You demonstrate a high level of cognitive flexibility and intentional "
            "self-development. Your decisions, behaviors, and habits consistently "
            "support lifelong learning, adaptability, and performance. You "
            "understand that sustained excellence depends on continuous refinement "
            "rather than perfection."
        ),
        "focus": (
            "Continue challenging yourself with greater complexity, mentor others, "
            "and protect your progress through balance, recovery, and lifelong "
            "learning."
        ),
    },
    5: {
        "range": (81, 100),
        "name": "Master",
        "mountain": "Everest",
        "description": (
            "You have reached an exceptional level of neuroplasticity. Your brain "
            "demonstrates remarkable adaptability, resilience, and capacity for "
            "continuous learning. You intentionally shape your thoughts, habits, "
            "and behaviors while maintaining the biological and cognitive "
            "conditions that allow your brain to perform at its highest potential."
        ),
        "focus": (
            "Inspire others, continue pushing your boundaries, and remember that "
            "mastery is not a destination—it is a lifelong commitment to growth."
        ),
    },
}
