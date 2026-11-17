from pydantic import BaseModel, Field
from typing import List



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
class LeftCognitive(BaseModel):
    analytical: Metric = Field(default_factory=Metric)
    sequential: Metric = Field(default_factory=Metric)
    literal: Metric = Field(default_factory=Metric)
    causalThinking: Metric = Field(default_factory=Metric)


class LeftLinguistic(BaseModel):
    precisionWords: Metric = Field(default_factory=Metric)
    evidenceBasedLanguage: Metric = Field(default_factory=Metric)
    definitionsRequested: Metric = Field(default_factory=lambda: Metric(frequency="LOW"))
    lowMetaphoricity: Metric = Field(default_factory=Metric)


class LeftEmotional(BaseModel):
    controlledAffect: Metric = Field(default_factory=Metric)
    lowEmotionalIntensity: Metric = Field(default_factory=Metric)
    discomfortWithAmbiguity: Metric = Field(default_factory=Metric)


class LeftBehavioral(BaseModel):
    planningStructuringBehavior: Metric = Field(default_factory=Metric)
    ruleReferencing: Metric = Field(default_factory=Metric)
    errorCorrection: Metric = Field(default_factory=Metric)
    taskLinearization: Metric = Field(default_factory=Metric)


class LeftSocial(BaseModel):
    directness: Metric = Field(default_factory=Metric)
    debateOrientation: Metric = Field(default_factory=Metric)
    competenceFocus: Metric = Field(default_factory=Metric)


class LeftRisk(BaseModel):
    riskAversion: Metric = Field(default_factory=Metric)
    preferenceForPredictability: Metric = Field(default_factory=Metric)


class LeftProfile(BaseModel):
    cognitive: LeftCognitive = Field(default_factory=LeftCognitive)
    linguistic: LeftLinguistic = Field(default_factory=LeftLinguistic)
    emotional: LeftEmotional = Field(default_factory=LeftEmotional)
    behavioral: LeftBehavioral = Field(default_factory=LeftBehavioral)
    social: LeftSocial = Field(default_factory=LeftSocial)
    risk: LeftRisk = Field(default_factory=LeftRisk)


class RightCognitive(BaseModel):
    holisticReasoning: Metric = Field(default_factory=lambda: Metric(frequency="LOW"))
    associativeThinking: Metric = Field(default_factory=Metric)
    imagisticThinking: Metric = Field(default_factory=lambda: Metric(frequency="LOW"))
    patternDetection: Metric = Field(default_factory=Metric)


class RightLinguistic(BaseModel):
    metaphorDensity: Metric = Field(default_factory=lambda: Metric(frequency="LOW"))
    sensoryEmotionalVocabulary: Metric = Field(default_factory=Metric)
    nonlinearityOfExpression: Metric = Field(default_factory=Metric)
    narrativeRichness: Metric = Field(default_factory=lambda: Metric(frequency="LOW"))


class RightEmotional(BaseModel):
    emotionalIntensity: Metric = Field(default_factory=Metric)
    intuitionDependence: Metric = Field(default_factory=lambda: Metric(frequency="LOW"))
    comfortWithAmbiguity: Metric = Field(default_factory=lambda: Metric(frequency="LOW"))


class RightBehavioral(BaseModel):
    flexibility: Metric = Field(default_factory=Metric)
    noveltySeeking: Metric = Field(default_factory=lambda: Metric(frequency="LOW"))
    creativeReframing: Metric = Field(default_factory=lambda: Metric(frequency="LOW"))
    multitaskingFlow: Metric = Field(default_factory=Metric)


class RightSocial(BaseModel):
    empathicAttunement: Metric = Field(default_factory=lambda: Metric(frequency="LOW"))
    connectionFocus: Metric = Field(default_factory=Metric)
    expressiveness: Metric = Field(default_factory=Metric)


class RightRisk(BaseModel):
    riskOpenness: Metric = Field(default_factory=lambda: Metric(frequency="LOW"))
    curiosityNoveltyDesire: Metric = Field(default_factory=lambda: Metric(frequency="LOW"))


class RightProfile(BaseModel):
    cognitive: RightCognitive = Field(default_factory=RightCognitive)
    linguistic: RightLinguistic = Field(default_factory=RightLinguistic)
    emotional: RightEmotional = Field(default_factory=RightEmotional)
    behavioral: RightBehavioral = Field(default_factory=RightBehavioral)
    social: RightSocial = Field(default_factory=RightSocial)
    risk: RightRisk = Field(default_factory=RightRisk)


class BrainDominance(BaseModel):
    left: float = Field(
        default=0,
        ge=0,
        le=100,
        description="left  score from 0 (no negativity) to 100 (very high negativity)"
    )
    right: float = Field(
        default=0,
        ge=0,
        le=100,
        description="right  score from 0 (no negativity) to 100 (very high negativity)"
    )
class HemisphereProfile(BaseModel):
    percentage: BrainDominance = Field(default_factory=BrainDominance)
    
    left: LeftProfile = Field(default_factory=LeftProfile)
    right: RightProfile = Field(default_factory=RightProfile)

