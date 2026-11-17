from pydantic import BaseModel, Field
from typing import List, Literal

class InsightItem(BaseModel):
    title: str = Field(
        ...,
        description="Short summary describing the identified insight, goal, challenge, emotion, behavior, or signal."
    )

    score: int = Field(
        0,
        description="Current strength of the insight from 0 (weak) to 4 (strong and recurring)."
    )

    evidence: List[str] = Field(
        default_factory=list,
        description="Specific user statements that support or justify this insight."
    )

    frequency: Literal["LOW", "MODERATE", "HIGH"] = Field(
        default="MODERATE",
        description="How frequently this insight appears within the analyzed conversations."
    )

    confidence: int = Field(
        0,
        description="Confidence from 0 to 100 that this insight represents a real and persistent user pattern."
    )

    trend: Literal[
        "NEW",
        "INCREASING",
        "STABLE",
        "DECLINING"
    ] = Field(
        default="STABLE",
        description="How this insight evolved across historical analyses."
    )

    summary: str = Field(
        default="",
        description="Brief explanation summarizing the overall interpretation of this insight across multiple analyses."
    )


class UserGoals(BaseModel):
    explicitGoals: List[InsightItem] = Field(
        default_factory=list,
        description="Goals directly and explicitly stated by the user."
    )

    implicitGoals: List[InsightItem] = Field(
        default_factory=list,
        description="Goals inferred from context, behavior, or recurring themes, even if not directly stated."
    )

    shortTermGoals: List[InsightItem] = Field(
        default_factory=list,
        description="Goals the user wants to achieve in the near future."
    )

    longTermGoals: List[InsightItem] = Field(
        default_factory=list,
        description="Long-range ambitions, aspirations, or future objectives."
    )

    emotionalDrivers: List[InsightItem] = Field(
        default_factory=list,
        description="Emotional motivations driving the user's actions, decisions, or goals."
    )

    clarityOfGoals: List[InsightItem] = Field(
        default_factory=list,
        description="Indicators showing how clearly or ambiguously the user understands and defines their goals."
    )


class UserChallenges(BaseModel):
    internalBarriers: List[InsightItem] = Field(
        default_factory=list,
        description="Internal obstacles such as fear, self-doubt, anxiety, lack of confidence, or procrastination."
    )

    externalConstraints: List[InsightItem] = Field(
        default_factory=list,
        description="External limitations such as time, money, resources, environment, or responsibilities."
    )

    skillGaps: List[InsightItem] = Field(
        default_factory=list,
        description="Missing skills, knowledge, or competencies preventing progress."
    )

    behavioralPatterns: List[InsightItem] = Field(
        default_factory=list,
        description="Recurring habits or behavioral tendencies that negatively affect progress."
    )

    decisionDifficulty: List[InsightItem] = Field(
        default_factory=list,
        description="Areas where the user struggles to make decisions, commit, or choose between options."
    )

    inconsistency: List[InsightItem] = Field(
        default_factory=list,
        description="Patterns showing inconsistency between goals, intentions, statements, or actions."
    )


class BehavioralSignals(BaseModel):
    motivations: List[InsightItem] = Field(
        default_factory=list,
        description="Sources of motivation, ambition, personal drivers, and reasons behind taking action."
    )

    clarities: List[InsightItem] = Field(
        default_factory=list,
        description="Indicators of clear thinking, understanding, direction, priorities, or certainty."
    )

    emotions: List[InsightItem] = Field(
        default_factory=list,
        description="Emotional states expressed or inferred from the user's language and behavior."
    )

    avoidancePatterns: List[InsightItem] = Field(
        default_factory=list,
        description="Signs of avoidance, resistance, deflection, procrastination, or unwillingness to address specific topics."
    )

    contradictions: List[InsightItem] = Field(
        default_factory=list,
        description="Conflicting statements, beliefs, goals, or behaviors identified in the conversation."
    )


class UserInsightProfile(BaseModel):
    goals: UserGoals = Field(
        default_factory=UserGoals,
        description="Structured analysis of the user's goals and motivations."
    )

    challenges: UserChallenges = Field(
        default_factory=UserChallenges,
        description="Structured analysis of obstacles, limitations, and difficulties faced by the user."
    )

    signals: BehavioralSignals = Field(
        default_factory=BehavioralSignals,
        description="Behavioral and emotional indicators extracted from the conversation."
    )