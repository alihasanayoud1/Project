from typing import List, Literal
from pydantic import BaseModel, ConfigDict, Field


class Observation(BaseModel):
    dimension: str = Field(
        ...,
        description="Which of the 23 profiling dimensions the observation relates to "
                    "(e.g. 'Core motivation', 'Attention bias', 'Need for autonomy')."
    )
    observation: str = Field(
        ...,
        description="Short description of the observed behaviour, thought, emotion, or "
                    "motivation."
    )
    evidence: List[str] = Field(
        default_factory=list,
        description="Concrete user statements (quoted or paraphrased) supporting the "
                    "observation."
    )
    confidenceCoefficient: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Evidence confidence from 0 to 1."
    )
    supportedSubtypes: List[str] = Field(
        default_factory=list,
        description="Subtypes for which the observation is psychologically characteristic, "
                    "e.g. ['sp1','so4','sx4']. Each receives pointsAwarded = "
                    "1 x confidenceCoefficient."
    )
    pointsAwarded: float = Field(
        default=0.0,
        ge=0.0,
        description="Points added to each supported subtype for this observation "
                    "(1 x confidenceCoefficient)."
    )


class SubtypeScores(BaseModel):
    """One named field per subtype so the schema shows every key to fill; an open
    dict schema lets the model return {} as a valid answer."""
    model_config = ConfigDict(extra="forbid")

    sp1: float = Field(default=0.0, ge=0.0)
    so1: float = Field(default=0.0, ge=0.0)
    sx1: float = Field(default=0.0, ge=0.0)
    sp2: float = Field(default=0.0, ge=0.0)
    so2: float = Field(default=0.0, ge=0.0)
    sx2: float = Field(default=0.0, ge=0.0)
    sp3: float = Field(default=0.0, ge=0.0)
    so3: float = Field(default=0.0, ge=0.0)
    sx3: float = Field(default=0.0, ge=0.0)
    sp4: float = Field(default=0.0, ge=0.0)
    so4: float = Field(default=0.0, ge=0.0)
    sx4: float = Field(default=0.0, ge=0.0)
    sp5: float = Field(default=0.0, ge=0.0)
    so5: float = Field(default=0.0, ge=0.0)
    sx5: float = Field(default=0.0, ge=0.0)
    sp6: float = Field(default=0.0, ge=0.0)
    so6: float = Field(default=0.0, ge=0.0)
    sx6: float = Field(default=0.0, ge=0.0)
    sp7: float = Field(default=0.0, ge=0.0)
    so7: float = Field(default=0.0, ge=0.0)
    sx7: float = Field(default=0.0, ge=0.0)
    sp8: float = Field(default=0.0, ge=0.0)
    so8: float = Field(default=0.0, ge=0.0)
    sx8: float = Field(default=0.0, ge=0.0)
    sp9: float = Field(default=0.0, ge=0.0)
    so9: float = Field(default=0.0, ge=0.0)
    sx9: float = Field(default=0.0, ge=0.0)


class TopCandidate(BaseModel):
    subtype: str = Field(..., description="Subtype label, e.g. 'sx8'.")
    coreType: int = Field(..., ge=1, le=9, description="Underlying core Enneagram type (1-9).")
    instinct: Literal["sp", "so", "sx"] = Field(..., description="Instinctual variant.")
    rank: int = Field(..., ge=1, le=3, description="Rank among the top three candidates (1 = highest).")


class CoreTypeSeparation(BaseModel):
    structuralPattern: Literal["A-A-A", "A-A-B", "A-B-A", "A-B-B", "A-B-C", "INSUFFICIENT"] = Field(
        ...,
        description="Pattern of the top candidates' core types, or INSUFFICIENT when fewer than three have evidence."
    )
    competingCoreFamilies: List[int] = Field(default_factory=list)
    relativePercentageGap: float = Field(default=0.0, ge=0.0, le=100.0)
    additionalScreeningRequired: bool = Field(default=True)


class InstinctEvidence(BaseModel):
    sp: List[str] = Field(default_factory=list, description="Evidence for Self-Preservation.")
    so: List[str] = Field(default_factory=list, description="Evidence for Social.")
    sx: List[str] = Field(default_factory=list, description="Evidence for Sexual / One-to-One.")


class InstinctRanking(BaseModel):
    dominant: Literal["SP", "SO", "SX"] | None = None
    secondary: Literal["SP", "SO", "SX"] | None = None
    repressed: Literal["SP", "SO", "SX"] | None = None
    spConfidence: float | None = Field(default=None, ge=0.0, le=1.0)
    soConfidence: float | None = Field(default=None, ge=0.0, le=1.0)
    sxConfidence: float | None = Field(default=None, ge=0.0, le=1.0)
    consistentWithSubtypeRanking: bool | None = None


class EnneagramResult(BaseModel):
    dominantType: int = Field(
        default=0,
        ge=0,
        le=9,
        description="Leading core Enneagram type (1-9); 0 if not yet determinable."
    )
    dominantSubtype: str = Field(
        default="",
        description="Leading subtype label, e.g. 'sx8'; empty if not yet determinable."
    )
    typeConfidence: float = Field(
        default=0.0,
        ge=0.0,
        le=100.0,
        description="Confidence in the core-type hypothesis (0-100)."
    )
    subtypeConfidence: float = Field(
        default=0.0,
        ge=0.0,
        le=100.0,
        description="Confidence in the subtype hypothesis (0-100)."
    )
    conclusive: bool = Field(
        default=False,
        description="True only when the competing core-type families are sufficiently "
                    "separated to conclude."
    )

class EnneagramProfile(BaseModel):
    # Field order is the order the model writes the JSON in: evidence first, then the
    # values computed from it, and the result last.
    observations: List[Observation] = Field(
        default_factory=list,
        description="All scored observations extracted from this conversation."
    )
    scores: SubtypeScores = Field(
        default_factory=SubtypeScores,
        description="Per subtype, the sum of pointsAwarded over the observations that support it."
    )
    topCandidates: List[TopCandidate] = Field(default_factory=list, description="Up to three positive-scoring subtypes.")
    coreSeparation: CoreTypeSeparation = Field(default_factory=lambda: CoreTypeSeparation(structuralPattern="INSUFFICIENT"))

    instinctEvidence: InstinctEvidence = Field(default_factory=InstinctEvidence)
    instinct: InstinctRanking = Field(default_factory=InstinctRanking)

    result: EnneagramResult = Field(default_factory=EnneagramResult)
