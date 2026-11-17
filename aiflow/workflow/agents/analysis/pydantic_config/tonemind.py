from pydantic import BaseModel, Field
from typing import List, Literal


class Metric(BaseModel):
    score: int = Field(
        0,
        ge=0,
        le=4,
        description="Integer score from 0 (not present) to 4 (strongly present and recurring)"
    )

    evidenceExamples: List[str] = Field(
        default_factory=list,
        description=(
            "Concrete examples extracted from the user's language or behavior "
            "that justify the score."
        )
    )

    frequency: Literal["LOW", "MODERATE", "HIGH"] = Field(
        default="MODERATE",
        description=(
            "Frequency of the observed behavior or communication pattern."
        )
    )


class PragmaticProfile(BaseModel):
    goalFocused: Metric = Field(default_factory=Metric)
    solutionOriented: Metric = Field(default_factory=Metric)
    efficiencyDriven: Metric = Field(default_factory=Metric)
    conciseCommunication: Metric = Field(default_factory=Metric)
    prioritizesResults: Metric = Field(default_factory=Metric)
    asksDirectQuestions: Metric = Field(default_factory=Metric)
    lowEmotionalExpression: Metric = Field(default_factory=Metric)
    actionBias: Metric = Field(default_factory=Metric)
    practicalDecisionMaking: Metric = Field(default_factory=Metric)
    outcomeMeasurement: Metric = Field(default_factory=Metric)
    structuredThinking: Metric = Field(default_factory=Metric)
    prefersClearInstructions: Metric = Field(default_factory=Metric)

class EmotionalProfile(BaseModel):
    emotionallyExpressive: Metric = Field(default_factory=Metric)
    validationSeeking: Metric = Field(default_factory=Metric)
    empathyFocused: Metric = Field(default_factory=Metric)
    emotionallyReactive: Metric = Field(default_factory=Metric)
    relationshipCentered: Metric = Field(default_factory=Metric)
    sharesPersonalFeelings: Metric = Field(default_factory=Metric)
    sensitivityToTone: Metric = Field(default_factory=Metric)
    reassuranceSeeking: Metric = Field(default_factory=Metric)
    affectDrivenDecisions: Metric = Field(default_factory=Metric)
    vulnerableCommunication: Metric = Field(default_factory=Metric)
    moodInfluencedReasoning: Metric = Field(default_factory=Metric)
    emotionalNuance: Metric = Field(default_factory=Metric)


class NaturalProfile(BaseModel):
    balancedReasoning: Metric = Field(default_factory=Metric)
    adaptiveCommunication: Metric = Field(default_factory=Metric)
    moderateEmotionalExpression: Metric = Field(default_factory=Metric)
    contextAwareResponses: Metric = Field(default_factory=Metric)
    flexibleThinking: Metric = Field(default_factory=Metric)
    authenticTone: Metric = Field(default_factory=Metric)
    conversationalStability: Metric = Field(default_factory=Metric)
    balancedSelfExpression: Metric = Field(default_factory=Metric)
    realisticExpectations: Metric = Field(default_factory=Metric)
    sociallyNaturalInteraction: Metric = Field(default_factory=Metric)
    groundedPerspective: Metric = Field(default_factory=Metric)
    emotionallyRegulated: Metric = Field(default_factory=Metric)

class PersonalityScores(BaseModel):
    pragmatic: float = Field(
        default=0,
        ge=0,
        le=100,
        description="Pragmatic tendency score"
    )

    emotional: float = Field(
        default=0,
        ge=0,
        le=100,
        description="Emotional tendency score"
    )

    natural: float = Field(
        default=0,
        ge=0,
        le=100,
        description="Balanced/Natural tendency score"
    )


class PersonalityResult(BaseModel):
    dominant_style: Literal[
        "Pragmatic",
        "Emotional",
        "Natural"
    ] = Field(
        description="Dominant communication/personality style"
    )

    confidence: int = Field(
        ge=0,
        le=100,
        description="Confidence level in classification"
    )

class UserPersonalityTone(BaseModel):
    result: PersonalityResult = Field(default_factory=PersonalityResult)
    percentage: PersonalityScores = Field(default_factory=PersonalityScores)
    pragmatic: PragmaticProfile = Field(default_factory=PragmaticProfile)
    emotional: EmotionalProfile = Field(default_factory=EmotionalProfile)
    natural: NaturalProfile = Field(default_factory=NaturalProfile)