from typing import Annotated, List, Literal
from pydantic import BaseModel, Field, RootModel, model_validator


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


class SubtypeScores(RootModel[dict[str, Annotated[float, Field(ge=0)]]]):
    @model_validator(mode="after")
    def validate_subtype_keys(self):
        valid_keys = {f"{instinct}{core}" for core in range(1, 10) for instinct in ("sp", "so", "sx")}
        invalid_keys = self.root.keys() - valid_keys
        if invalid_keys:
            raise ValueError(f"Unknown Enneagram subtype keys: {sorted(invalid_keys)}")
        return self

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
    result: EnneagramResult = Field(default_factory=EnneagramResult)
    scores: SubtypeScores = Field(default_factory=lambda: SubtypeScores({}))
    topCandidates: List[TopCandidate] = Field(default_factory=list, description="Up to three positive-scoring subtypes.")
    coreSeparation: CoreTypeSeparation = Field(default_factory=lambda: CoreTypeSeparation(structuralPattern="INSUFFICIENT"))

    instinct: InstinctRanking = Field(default_factory=InstinctRanking)
    instinctEvidence: InstinctEvidence = Field(default_factory=InstinctEvidence)

    observations: List[Observation] = Field(
        default_factory=list,
        description="All scored observations extracted from the current stage only."
    )
