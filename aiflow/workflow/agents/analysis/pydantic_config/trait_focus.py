from typing import Dict, Optional
from pydantic import BaseModel, Field

class TraitFocusProfile(BaseModel):
    selectedTraits: Dict[str, str] = Field( default_factory=dict)
    reasoning: str = Field(default="")
    traitInsights: Dict[str, str] = Field(default_factory=dict)
    traitDescriptions: Dict[str, str] = Field(default_factory=dict,description="Human-readable descriptions for each trait")
    kpiResults: Optional[dict] = Field(default=None)
    isPartialProfile: bool = Field(default=False)
    putSuccess: bool = Field(default=False)