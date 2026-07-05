from __future__ import annotations

import json
from typing import Any

import httpx
import requests

from app.services.cache.provider_cache import JsonContainer
from app.services.llm.minimax import MiniMaxJsonResult
from app.services.provider_models import ProviderServiceError


class OpenAICompatibleChatService:
    def __init__(
        self,
        *,
        http_client: httpx.Client,
        base_url: str,
        api_key: str,
        model: str,
    ) -> None:
        self._http_client = http_client
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key.strip()
        self._model = model.strip()

    @property
    def model(self) -> str:
        return self._model

    def complete_json(
        self,
        *,
        messages: list[dict[str, Any]],
        max_completion_tokens: int = 700,
        temperature: float = 0.0,
        top_p: float = 1.0,
    ) -> MiniMaxJsonResult:
        if not self._api_key:
            raise ProviderServiceError("OpenAI-compatible API key is not configured")

        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": temperature,
            "top_p": top_p,
            "max_tokens": max_completion_tokens,
        }

        response_payload = self._send_request(payload)

        raw_content = self._content_from_response(response_payload)
        output_json = self._parse_json_content(raw_content)

        usage = response_payload.get("usage", {})
        usage_payload = usage if isinstance(usage, dict) else {}

        return MiniMaxJsonResult(
            output_json=output_json,
            input_tokens=self._as_int(usage_payload.get("prompt_tokens")),
            output_tokens=self._as_int(usage_payload.get("completion_tokens")),
            total_tokens=self._as_int(usage_payload.get("total_tokens")),
            raw_content=raw_content,
        )

    def _send_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._base_url}/chat/completions"

        print("=" * 60)
        print("SEND TO CODEX VIA REQUESTS")
        print("URL:", url)
        print("MODEL:", payload.get("model"))
        print("MAX_TOKENS:", payload.get("max_tokens"))
        print("=" * 60)

        try:
            response = requests.post(
                url,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=(10, 90),
            )
        except requests.RequestException as exc:
            raise ProviderServiceError(
                f"OpenAI-compatible request failed: {exc}"
            ) from exc

        print("=" * 60)
        print("CODEX STATUS:", response.status_code)
        print("CODEX RAW RESPONSE:")
        print(response.text)
        print("=" * 60)

        if response.status_code >= 400:
            raise ProviderServiceError(
                f"OpenAI-compatible request failed: {response.status_code} {response.text}"
            )

        try:
            result = response.json()
        except ValueError as exc:
            raise ProviderServiceError("OpenAI-compatible response was not valid JSON") from exc

        if not isinstance(result, dict):
            raise ProviderServiceError("OpenAI-compatible response was not a JSON object")

        return result

    def _content_from_response(self, response_payload: object) -> str:
        if not isinstance(response_payload, dict):
            raise ProviderServiceError("OpenAI-compatible response was not a JSON object")

        choices = response_payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderServiceError("OpenAI-compatible response did not include choices")

        first_choice = choices[0]
        if not isinstance(first_choice, dict):
            raise ProviderServiceError("OpenAI-compatible response choice was invalid")

        message = first_choice.get("message")
        if not isinstance(message, dict):
            raise ProviderServiceError("OpenAI-compatible response message was invalid")

        content = message.get("content")

        if isinstance(content, str) and content.strip():
            return content.strip()

        raise ProviderServiceError("OpenAI-compatible response content was empty")

    def _parse_json_content(self, raw_content: str) -> JsonContainer:
        try:
            parsed = json.loads(raw_content)
        except json.JSONDecodeError:
            parsed = json.loads(self._extract_json_slice(raw_content))

        if not isinstance(parsed, (dict, list)):
            raise ProviderServiceError(
                "OpenAI-compatible response JSON must be an object or array"
            )

        return parsed

    def _extract_json_slice(self, raw_content: str) -> str:
        object_start = raw_content.find("{")
        array_start = raw_content.find("[")

        starts = [index for index in (object_start, array_start) if index >= 0]
        if not starts:
            raise ProviderServiceError("OpenAI-compatible response did not contain JSON")

        start = min(starts)
        end = raw_content.rfind("}") if raw_content[start] == "{" else raw_content.rfind("]")

        if end < start:
            raise ProviderServiceError("OpenAI-compatible response JSON was incomplete")

        return raw_content[start : end + 1]

    def _as_int(self, value: object) -> int:
        return int(value) if isinstance(value, int) else 0