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

class ThinkingCognitive(BaseModel):
    analyticalReasoning: Metric = Field(default_factory=Metric)
    systematicProcessing: Metric = Field(default_factory=Metric)
    causeEffectReasoning: Metric = Field(default_factory=Metric)
    objectiveAnalysis: Metric = Field(default_factory=Metric)
    criticalEvidenceEvaluation: Metric = Field(default_factory=Metric)
    complexityTolerance: Metric = Field(default_factory=Metric)

class ThinkingDecision(BaseModel):
    logicalStepDecisions: Metric = Field(default_factory=Metric)
    evidenceOverEmotion: Metric = Field(default_factory=Metric)
    riskAssessmentForecasting: Metric = Field(default_factory=Metric)
    emotionalDetachment: Metric = Field(default_factory=Metric)
    decisiveness: Metric = Field(default_factory=Metric)
    costBenefitAnalysis: Metric = Field(default_factory=Metric)

class ThinkingProblemSolving(BaseModel):
    problemDecomposition: Metric = Field(default_factory=Metric)
    hypothesisTesting: Metric = Field(default_factory=Metric)
    linearPlanning: Metric = Field(default_factory=Metric)
    theoreticalModeling: Metric = Field(default_factory=Metric)
    rootCauseFocus: Metric = Field(default_factory=Metric)
    optimizationFocus: Metric = Field(default_factory=Metric)

class ThinkingCommunication(BaseModel):
    precisionLanguage: Metric = Field(default_factory=Metric)
    abstractLanguage: Metric = Field(default_factory=Metric)
    logicalStructure: Metric = Field(default_factory=Metric)
    clarifyingQuestions: Metric = Field(default_factory=Metric)
    evidenceBasedArguments: Metric = Field(default_factory=Metric)
    emotionalNeutrality: Metric = Field(default_factory=Metric)

class ThinkingProfile(BaseModel):
    cognitive: ThinkingCognitive = Field(default_factory=ThinkingCognitive)
    decision: ThinkingDecision = Field(default_factory=ThinkingDecision)
    problemSolving: ThinkingProblemSolving = Field(default_factory=ThinkingProblemSolving)
    communication: ThinkingCommunication = Field(default_factory=ThinkingCommunication)


class FeelingCognitive(BaseModel):
    emotionalSignalSensitivity: Metric = Field(default_factory=Metric)
    internalFeelingsProcessing: Metric = Field(default_factory=Metric)
    emotionalResonance: Metric = Field(default_factory=Metric)
    emotionalPerceptionColoring: Metric = Field(default_factory=Metric)
    emotionalDepth: Metric = Field(default_factory=Metric)
    emotionalMeaningPriority: Metric = Field(default_factory=Metric)

class FeelingDecision(BaseModel):
    valuesGuidedDecisions: Metric = Field(default_factory=Metric)
    emotionalAlignment: Metric = Field(default_factory=Metric)
    harmonyPriority: Metric = Field(default_factory=Metric)
    conflictAvoidance: Metric = Field(default_factory=Metric)
    subjectiveWeight: Metric = Field(default_factory=Metric)
    emotionalHesitation: Metric = Field(default_factory=Metric)


class FeelingProblemSolving(BaseModel):
    peopleImpactFocus: Metric = Field(default_factory=Metric)
    emotionalDiscomfortMinimization: Metric = Field(default_factory=Metric)
    empathyBasedUnderstanding: Metric = Field(default_factory=Metric)
    creativeCompromise: Metric = Field(default_factory=Metric)
    contextualSensitivity: Metric = Field(default_factory=Metric)
    emotionalClosureNeed: Metric = Field(default_factory=Metric)


class FeelingCommunication(BaseModel):
    warmthExpression: Metric = Field(default_factory=Metric)
    emotionalVocabulary: Metric = Field(default_factory=Metric)
    diplomaticLanguage: Metric = Field(default_factory=Metric)
    reassuranceValidation: Metric = Field(default_factory=Metric)
    relationshipNarratives: Metric = Field(default_factory=Metric)
    nonverbalEmotionalAttention: Metric = Field(default_factory=Metric)


class FeelingProfile(BaseModel):
    cognitive: FeelingCognitive = Field(default_factory=FeelingCognitive)
    decision: FeelingDecision = Field(default_factory=FeelingDecision)
    problemSolving: FeelingProblemSolving = Field(default_factory=FeelingProblemSolving)
    communication: FeelingCommunication = Field(default_factory=FeelingCommunication)


class ThinkingFeelingScore(BaseModel):
    thinking: float = Field(
        default=0,
        ge=0,
        le=100,
        description="thinking  score from 0 (no negativity) to 100 (very high negativity)"
    )
    feeling: float = Field(
        default=0,
        ge=0,
        le=100,
        description="feeling  score from 0 (no negativity) to 100 (very high negativity)"
    )
class EmotionalRationalProfile(BaseModel):
    percentage: ThinkingFeelingScore = Field(default_factory=ThinkingFeelingScore)
    thinking: ThinkingProfile = Field(default_factory=ThinkingProfile)
    feeling: FeelingProfile = Field(default_factory=FeelingProfile)

