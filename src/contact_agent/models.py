"""Which model drives the agent, chosen by configuration.

AGENT_MODEL=scripted   the deterministic model in scripted.py, playing the decisions
                       written in the scenario file. Every test, the demo and the
                       evaluation in this repository use it.
AGENT_MODEL=bedrock    strands' BedrockModel with BEDROCK_MODEL_ID, for playing the same
                       scenario customers against a foundation model in an AWS account.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

from strands.models import Model

from .scripted import ScriptedModel, Step

PROVIDERS = ("scripted", "bedrock")


def configured_provider() -> str:
    provider = os.environ.get("AGENT_MODEL", "scripted")
    if provider not in PROVIDERS:
        raise ValueError(f"AGENT_MODEL must be one of {PROVIDERS}, got {provider!r}")
    return provider


def build_model(provider: str, *, script: Sequence[Sequence[Step]] | None = None) -> Model:
    if provider == "scripted":
        if script is None:
            raise ValueError("the scripted model needs a script")
        return ScriptedModel(script)
    if provider == "bedrock":
        from strands.models.bedrock import BedrockModel

        model_id = os.environ.get("BEDROCK_MODEL_ID")
        if not model_id:
            raise ValueError("AGENT_MODEL=bedrock needs BEDROCK_MODEL_ID")
        return BedrockModel(model_id=model_id, region_name=os.environ.get("BEDROCK_REGION"), temperature=0.0)
    raise ValueError(f"unknown model provider {provider!r}")
