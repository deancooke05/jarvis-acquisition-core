from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from ..enums import AIStage, CredentialStatus
from ..schemas import AIAssessment, ReasoningPacket


class AIProviderError(RuntimeError):
    pass


class AIProviderUnavailable(AIProviderError):
    pass


@dataclass(slots=True)
class AIRequest:
    packet: ReasoningPacket
    stage: AIStage
    image_urls: list[str] = field(default_factory=list)


@dataclass(slots=True)
class AIProviderResult:
    assessment: AIAssessment
    provider: str
    model: str
    raw_response: dict[str, Any] | None
    usage: dict[str, Any]


class AIProvider(Protocol):
    name: str

    @property
    def credential_status(self) -> CredentialStatus: ...

    async def analyse(self, request: AIRequest) -> AIProviderResult: ...

    async def close(self) -> None: ...
