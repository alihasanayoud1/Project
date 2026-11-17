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

class NegativeCognitive(BaseModel):
    threatLossFocus: Metric = Field(default_factory=Metric)
    problemDetectionFirst: Metric = Field(default_factory=Metric)
    constraintBasedEvaluation: Metric = Field(default_factory=Metric)
    pastFailureAnchor: Metric = Field(default_factory=Metric)
    pessimisticRealism: Metric = Field(default_factory=Metric)
    certaintyPriority: Metric = Field(default_factory=Metric)


class NegativeBehavior(BaseModel):
    weaknessAnalysis: Metric = Field(default_factory=Metric)
    warningSignalScanning: Metric = Field(default_factory=Metric)
    stressTestingIdeas: Metric = Field(default_factory=Metric)
    criticalFiltering: Metric = Field(default_factory=Metric)
    riskMitigationPreference: Metric = Field(default_factory=Metric)
    skepticismProtection: Metric = Field(default_factory=Metric)


class NegativeEmotional(BaseModel):
    emotionalRestraint: Metric = Field(default_factory=Metric)
    disappointmentSensitivity: Metric = Field(default_factory=Metric)
    expectationLowering: Metric = Field(default_factory=Metric)
    preparednessSafety: Metric = Field(default_factory=Metric)
    emotionalGuarding: Metric = Field(default_factory=Metric)


class NegativeCommunication(BaseModel):
    problemLanguage: Metric = Field(default_factory=Metric)
    cautionaryPhrasing: Metric = Field(default_factory=Metric)
    missingFocus: Metric = Field(default_factory=Metric)
    seriousTone: Metric = Field(default_factory=Metric)
    explicitConcern: Metric = Field(default_factory=Metric)


class NegativeDecision(BaseModel):
    riskAvoidanceDecisions: Metric = Field(default_factory=Metric)
    downsideControlRequired: Metric = Field(default_factory=Metric)
    incrementalChangePreference: Metric = Field(default_factory=Metric)
    certaintyBeforeAction: Metric = Field(default_factory=Metric)
    safetyOptimization: Metric = Field(default_factory=Metric)


class NegativeSocial(BaseModel):
    tensionDetection: Metric = Field(default_factory=Metric)
    rejectionSensitivity: Metric = Field(default_factory=Metric)
    expectationLoweringRelationships: Metric = Field(default_factory=Metric)
    breakdownAnticipation: Metric = Field(default_factory=Metric)
    boundaryFocus: Metric = Field(default_factory=Metric)


class NegativeBehavioralPatterns(BaseModel):
    riskAvoidanceBehavior: Metric = Field(default_factory=Metric)
    familiarityPreference: Metric = Field(default_factory=Metric)
    defensivePlanning: Metric = Field(default_factory=Metric)
    worstCasePreparation: Metric = Field(default_factory=Metric)
    conservativeUncertaintyAction: Metric = Field(default_factory=Metric)


class NegativeProfile(BaseModel):
    cognitive: NegativeCognitive = Field(default_factory=NegativeCognitive)
    behavior: NegativeBehavior = Field(default_factory=NegativeBehavior)
    emotional: NegativeEmotional = Field(default_factory=NegativeEmotional)
    communication: NegativeCommunication = Field(default_factory=NegativeCommunication)
    decision: NegativeDecision = Field(default_factory=NegativeDecision)
    social: NegativeSocial = Field(default_factory=NegativeSocial)
    behavioralPatterns: NegativeBehavioralPatterns = Field(default_factory=NegativeBehavioralPatterns)


# =========================
# POSITIVE
# =========================
class PositiveCognitive(BaseModel):
    opportunityGainFocus: Metric = Field(default_factory=Metric)
    possibilityDetectionFirst: Metric = Field(default_factory=Metric)
    potentialCapacityEvaluation: Metric = Field(default_factory=Metric)
    futurePossibilityAnchor: Metric = Field(default_factory=Metric)
    optimisticOutlook: Metric = Field(default_factory=Metric)
    uncertaintyGrowthAcceptance: Metric = Field(default_factory=Metric)


class PositiveBehavior(BaseModel):
    solutionReframing: Metric = Field(default_factory=Metric)
    progressSignalScanning: Metric = Field(default_factory=Metric)
    ideaFutureEnvisioning: Metric = Field(default_factory=Metric)
    creativeFiltering: Metric = Field(default_factory=Metric)
    experimentationPreference: Metric = Field(default_factory=Metric)
    hopeFuel: Metric = Field(default_factory=Metric)


class PositiveEmotional(BaseModel):
    meaningHopeRegulation: Metric = Field(default_factory=Metric)
    inspirationSensitivity: Metric = Field(default_factory=Metric)
    optimismProtection: Metric = Field(default_factory=Metric)
    trustFlowSafety: Metric = Field(default_factory=Metric)
    emotionalElevation: Metric = Field(default_factory=Metric)


class PositiveCommunication(BaseModel):
    solutionLanguage: Metric = Field(default_factory=Metric)
    encouragingPhrasing: Metric = Field(default_factory=Metric)
    developmentFocus: Metric = Field(default_factory=Metric)
    upliftingTone: Metric = Field(default_factory=Metric)
    optimisticSignal: Metric = Field(default_factory=Metric)


class PositiveDecision(BaseModel):
    growthPriorityDecisions: Metric = Field(default_factory=Metric)
    meaningfulUpsideAction: Metric = Field(default_factory=Metric)
    transformationalChangePreference: Metric = Field(default_factory=Metric)
    uncertaintyActionAcceptance: Metric = Field(default_factory=Metric)
    expansionOptimization: Metric = Field(default_factory=Metric)


class PositiveSocial(BaseModel):
    warmthAlignmentDetection: Metric = Field(default_factory=Metric)
    belongingSensitivity: Metric = Field(default_factory=Metric)
    goodwillEmphasis: Metric = Field(default_factory=Metric)
    resilienceAssumption: Metric = Field(default_factory=Metric)
    bondingFocus: Metric = Field(default_factory=Metric)


class PositiveBehavioralPatterns(BaseModel):
    expansionSeeking: Metric = Field(default_factory=Metric)
    noveltyEnjoyment: Metric = Field(default_factory=Metric)
    aspirationalPlanning: Metric = Field(default_factory=Metric)
    bestCaseEnvisioning: Metric = Field(default_factory=Metric)
    boldUncertaintyAction: Metric = Field(default_factory=Metric)


class PositiveProfile(BaseModel):
    cognitive: PositiveCognitive = Field(default_factory=PositiveCognitive)
    behavior: PositiveBehavior = Field(default_factory=PositiveBehavior)
    emotional: PositiveEmotional = Field(default_factory=PositiveEmotional)
    communication: PositiveCommunication = Field(default_factory=PositiveCommunication)
    decision: PositiveDecision = Field(default_factory=PositiveDecision)
    social: PositiveSocial = Field(default_factory=PositiveSocial)
    behavioralPatterns: PositiveBehavioralPatterns = Field(default_factory=PositiveBehavioralPatterns)


class MindsetScore(BaseModel):
    negative:float = Field(
        default=0,
        ge=0,
        le=100,
        description="Negative mindset score from 0 (no negativity) to 100 (very high negativity)"
    )
    positive: float = Field(
        default=0,
        ge=0,
        le=100,
        description="positive mindset score from 0 (no negativity) to 100 (very high negativity)"
    )
      
class MindsetProfile(BaseModel):
    percentage: MindsetScore = Field(default_factory=MindsetScore)
    
    negative: NegativeProfile = Field(default_factory=NegativeProfile)
    positive: PositiveProfile = Field(default_factory=PositiveProfile)

