from pydantic import BaseModel, Field
from typing import List,Literal

class Metric(BaseModel):
    score: int = Field(
        0,
        description="Integer score from 0 (not present) to 4 (strongly present and recurring)"
    )
    evidenceExamples: List[str] = Field(
        default_factory=list,
        description="Concrete examples or evidence extracted from the user's statements that justify the score. "
                    "Each element should illustrate why this score was given, e.g., user statements or observed behaviors."
    )
    frequency: str = Field(
        default="MODERATE",
        description="Frequency of the behavior or pattern: LOW (rarely observed), MODERATE (occasionally observed), HIGH (frequently observed)"
    )

class GenuineSelfAwareness(BaseModel):
    explicitSelfReflection: Metric = Field(default_factory=Metric)
    namesInternalStates: Metric = Field(default_factory=Metric)
    experienceVsInterpretation: Metric = Field(default_factory=Metric)
    acknowledgesBlindSpots: Metric = Field(default_factory=Metric)
    selfReactionQuestioning: Metric = Field(default_factory=Metric)
    alternativeExplanations: Metric = Field(default_factory=Metric)
    discomfortTolerance: Metric = Field(default_factory=Metric)
    feedbackInterest: Metric = Field(default_factory=Metric)
    healthyIStatements: Metric = Field(default_factory=Metric)
    ownsContribution: Metric = Field(default_factory=Metric)
    intentVsImpactAwareness: Metric = Field(default_factory=Metric)
    responsibilityWithSelfCompassion: Metric = Field(default_factory=Metric)
    nuancedEmotions: Metric = Field(default_factory=Metric)
    mixedEmotionsAwareness: Metric = Field(default_factory=Metric)
    triggerIdentification: Metric = Field(default_factory=Metric)
    updatesBeliefsWithData: Metric = Field(default_factory=Metric)
    multiPerspectiveCapacity: Metric = Field(default_factory=Metric)
    roleTraitStateDifferentiation: Metric = Field(default_factory=Metric)
    paradoxAcceptance: Metric = Field(default_factory=Metric)


class PseudoSelfAwareness(BaseModel):
    abstractSelfDescription: Metric = Field(default_factory=Metric)
    buzzwordSelfLanguage: Metric = Field(default_factory=Metric)
    overAgreeingWithoutInquiry: Metric = Field(default_factory=Metric)
    excessivePolitenessMasking: Metric = Field(default_factory=Metric)
    pseudoHumilitySelfBlame: Metric = Field(default_factory=Metric)
    reflectiveSoundingExternalization: Metric = Field(default_factory=Metric)
    toxicPositivity: Metric = Field(default_factory=Metric)
    emotionalFlattening: Metric = Field(default_factory=Metric)
    identityRigidity: Metric = Field(default_factory=Metric)
    traitOverIdentification: Metric = Field(default_factory=Metric)
    agreeableAvoidanceMasking: Metric = Field(default_factory=Metric)
    kindnessUsedForSuppression: Metric = Field(default_factory=Metric)
    passiveWisdomFraming: Metric = Field(default_factory=Metric)
    flatteringStaticSelfStory: Metric = Field(default_factory=Metric)
    complianceWithoutAgency: Metric = Field(default_factory=Metric)


class SelfAwarenessScore(BaseModel):
    genuine: float = Field(
        default=0,
        ge=0,
        le=100,
        description="genuine SelfAwareness score from 0 (no negativity) to 100 (very high negativity)"
    )
    pseudo: float = Field(
        default=0,
        ge=0,
        le=100,
        description="pseudo Self Awareness score from 0 (no negativity) to 100 (very high negativity)"
    )

class AwarenessResult(BaseModel):
    awareness_index: int = Field(
        ge=0,
        le=100,
        description="Final normalized awareness score (0–100) after applying penalties and caps."
    )

    awareness_band: Literal[
        "Low",
        "Transitional",
        "Evolving"
    ] = Field(
        description="Classification based on awareness_index: "
                    "0–33 Low, 34–66 Transitional, 67–100 Evolving"
    )
    
class SelfAwarenessProfile(BaseModel):
    result: AwarenessResult= Field(default_factory=AwarenessResult)
    
    percentage: SelfAwarenessScore = Field(default_factory=SelfAwarenessScore)
    
    genuine: GenuineSelfAwareness = Field(default_factory=GenuineSelfAwareness)
    pseudo: PseudoSelfAwareness = Field(default_factory=PseudoSelfAwareness)
