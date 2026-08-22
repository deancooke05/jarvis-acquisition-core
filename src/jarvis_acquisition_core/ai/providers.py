from __future__ import annotations

import json
from typing import Any

import httpx

from ..config import Settings
from ..enums import AIStage, CredentialStatus
from ..schemas import AIAssessment
from ..security import safe_untrusted_block, validate_public_url
from .base import (
    AIProviderError,
    AIProviderResult,
    AIProviderUnavailable,
    AIRequest,
)
from .prompts import ANALYSIS_TASK, SYSTEM_POLICY


class NullProvider:
    name = "null"

    @property
    def credential_status(self) -> CredentialStatus:
        return CredentialStatus.NOT_CONFIGURED

    async def analyse(self, request: AIRequest) -> AIProviderResult:
        raise AIProviderUnavailable("AI mode is off")

    async def close(self) -> None:
        return None


class ManualProvider:
    name = "manual"

    @property
    def credential_status(self) -> CredentialStatus:
        return CredentialStatus.CONFIGURED

    async def analyse(self, request: AIRequest) -> AIProviderResult:
        raise AIProviderUnavailable(
            "Manual mode exports a reasoning packet; import a schema-valid response separately"
        )

    async def close(self) -> None:
        return None


class OpenAIProvider:
    """Responses API client using strict JSON Schema and optional image inputs."""

    name = "openai"

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(60.0))
        self._owns_client = client is None
        self._status = (
            CredentialStatus.CONFIGURED
            if settings.openai_api_key and settings.ai_mode == "openai"
            else CredentialStatus.NOT_CONFIGURED
        )

    @property
    def credential_status(self) -> CredentialStatus:
        return self._status

    async def analyse(self, request: AIRequest) -> AIProviderResult:
        if not self.settings.openai_api_key or self.settings.ai_mode != "openai":
            raise AIProviderUnavailable("OpenAI is not configured")
        model = (
            self.settings.openai_light_model
            if request.stage == AIStage.LIGHT_CLASSIFIER
            else self.settings.openai_model
        )
        packet = request.packet.model_dump(mode="json")
        description = str(packet.pop("untrusted_listing_description", ""))
        text = (
            f"{ANALYSIS_TASK}\n\nSTRUCTURED FACTS:\n"
            f"{json.dumps(packet, sort_keys=True, default=str)}\n\n"
            f"{safe_untrusted_block('LISTING_CONTENT', description)}"
        )
        user_content: list[dict[str, Any]] = [{"type": "input_text", "text": text}]
        if request.stage in {AIStage.VISION, AIStage.FORENSIC}:
            for image_url in request.image_urls[:8]:
                validate_public_url(image_url)
                user_content.append(
                    {"type": "input_image", "image_url": image_url, "detail": "high"}
                )
        body = {
            "model": model,
            "store": False,
            "input": [
                {"role": "developer", "content": SYSTEM_POLICY},
                {"role": "user", "content": user_content},
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "jarvis_candidate_assessment",
                    "strict": True,
                    "schema": AIAssessment.model_json_schema(),
                }
            },
        }
        try:
            response = await self._client.post(
                f"{self.settings.openai_base_url.rstrip('/')}/responses",
                headers={
                    "Authorization": f"Bearer {self.settings.openai_api_key.get_secret_value()}",
                    "Content-Type": "application/json",
                },
                json=body,
            )
        except httpx.HTTPError as exc:
            self._status = CredentialStatus.DEGRADED
            raise AIProviderError("OpenAI service is unavailable") from exc
        if response.status_code in {401, 403}:
            self._status = CredentialStatus.INVALID
            raise AIProviderError("OpenAI rejected the configured credential")
        if response.status_code == 429:
            self._status = CredentialStatus.RATE_LIMITED
            raise AIProviderError("OpenAI rate limit reached")
        if response.status_code >= 500:
            self._status = CredentialStatus.DEGRADED
            raise AIProviderError(f"OpenAI service failed with {response.status_code}")
        if response.is_error:
            self._status = CredentialStatus.DEGRADED
            raise AIProviderError(f"OpenAI request failed with {response.status_code}")
        raw = dict(response.json())
        output_text = raw.get("output_text")
        if not output_text:
            pieces: list[str] = []
            for item in raw.get("output", []):
                for content in item.get("content", []):
                    if content.get("type") == "output_text" and content.get("text"):
                        pieces.append(str(content["text"]))
            output_text = "".join(pieces)
        if not output_text:
            raise AIProviderError("OpenAI response did not contain structured output text")
        try:
            assessment = AIAssessment.model_validate_json(output_text)
        except Exception as exc:
            raise AIProviderError("OpenAI returned malformed structured output") from exc
        self._status = CredentialStatus.CONFIGURED
        return AIProviderResult(
            assessment=assessment,
            provider=self.name,
            model=model,
            raw_response=raw,
            usage=dict(raw.get("usage", {})),
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def provider_for(settings: Settings) -> NullProvider | ManualProvider | OpenAIProvider:
    if settings.ai_mode == "openai":
        return OpenAIProvider(settings)
    if settings.ai_mode == "manual":
        return ManualProvider()
    return NullProvider()
