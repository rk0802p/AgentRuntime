"""Optional live Gemini REST adapter (implemented, live-unverified offline).

Uses only Python standard library HTTP inside ``asyncio.to_thread`` so the core
runtime requires no extra paid SDK packages. Credentials MUST be provided via
trusted operator configuration (explicit ``api_key`` or the ``GEMINI_API_KEY``
environment variable), never from model outputs or workflow payloads.

Status: **Implemented, live-unverified** in the offline test environment.
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request
from typing import Any

from agentruntime.models.model import (
    MessageRole,
    ModelRequest,
    ModelResponse,
    ModelStopReason,
    TokenUsage,
    ToolCallRequest,
)
from agentruntime.providers.base import ProviderCapabilities, ProviderError
from agentruntime.reliability.errors import ErrorCategory

_DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiProvider:
    """Minimal provider-normalized adapter for Google Gemini ``generateContent``."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = _DEFAULT_GEMINI_BASE_URL,
        name: str = "gemini",
        default_timeout_seconds: float = 30.0,
    ) -> None:
        self._name = name
        self._api_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY")
        self._base_url = base_url.rstrip("/")
        self._default_timeout_seconds = default_timeout_seconds
        self._capabilities = ProviderCapabilities(
            supports_tool_calling=True,
            supports_structured_output=True,
            supports_streaming=False,
        )

    @property
    def name(self) -> str:
        return self._name

    @property
    def capabilities(self) -> ProviderCapabilities:
        return self._capabilities

    def _build_payload(self, request: ModelRequest) -> dict[str, Any]:
        contents: list[dict[str, Any]] = []
        system_parts: list[dict[str, str]] = []

        for msg in request.messages:
            if msg.role is MessageRole.SYSTEM:
                if msg.content:
                    system_parts.append({"text": msg.content})
            elif msg.role is MessageRole.USER:
                contents.append({"role": "user", "parts": [{"text": msg.content or ""}]})
            elif msg.role is MessageRole.ASSISTANT:
                contents.append({"role": "model", "parts": [{"text": msg.content or ""}]})
            elif msg.role is MessageRole.TOOL:
                fn_name = msg.name or "tool"
                try:
                    response_obj = json.loads(msg.content) if msg.content else {}
                except json.JSONDecodeError:
                    response_obj = {"result": msg.content or ""}
                if not isinstance(response_obj, dict):
                    response_obj = {"result": response_obj}
                contents.append(
                    {
                        "role": "user",
                        "parts": [
                            {
                                "functionResponse": {
                                    "name": fn_name,
                                    "response": response_obj,
                                }
                            }
                        ],
                    }
                )

        payload: dict[str, Any] = {"contents": contents}
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}
        if request.tools:
            payload["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "parameters": tool.input_schema,
                        }
                        for tool in request.tools
                    ]
                }
            ]
        gen_config: dict[str, Any] = {}
        if request.max_output_tokens is not None:
            gen_config["maxOutputTokens"] = request.max_output_tokens
        if request.response_schema is not None:
            gen_config["responseMimeType"] = "application/json"
            gen_config["responseSchema"] = request.response_schema
        if gen_config:
            payload["generationConfig"] = gen_config
        return payload

    def _parse_response(self, request: ModelRequest, data: dict[str, Any]) -> ModelResponse:
        usage_meta = data.get("usageMetadata")
        if isinstance(usage_meta, dict):
            in_tok = usage_meta.get("promptTokenCount")
            out_tok = usage_meta.get("candidatesTokenCount")
            tot_tok = usage_meta.get("totalTokenCount")
            if any(isinstance(v, int) for v in (in_tok, out_tok, tot_tok)):
                usage = TokenUsage(
                    input_tokens=in_tok if isinstance(in_tok, int) else None,
                    output_tokens=out_tok if isinstance(out_tok, int) else None,
                    total_tokens=tot_tok if isinstance(tot_tok, int) else None,
                    known=True,
                )
            else:
                usage = TokenUsage.unknown()
        else:
            usage = TokenUsage.unknown()

        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise ProviderError(
                "Gemini response did not contain any candidates.",
                code="MALFORMED_PROVIDER_RESPONSE",
                category=ErrorCategory.HANDLER_FAILURE,
                retryable=False,
                provider_name=self._name,
            )
        first = candidates[0]
        parts = first.get("content", {}).get("parts", []) if isinstance(first, dict) else []
        texts: list[str] = []
        tool_calls: list[ToolCallRequest] = []
        for idx, part in enumerate(parts):
            if not isinstance(part, dict):
                continue
            if "text" in part and isinstance(part["text"], str):
                texts.append(part["text"])
            if "functionCall" in part and isinstance(part["functionCall"], dict):
                fc = part["functionCall"]
                tool_name = str(fc.get("name", ""))
                args = fc.get("args", {})
                if not isinstance(args, dict):
                    args = {}
                tool_calls.append(
                    ToolCallRequest(
                        call_id=f"gemini-call-{idx + 1}",
                        tool_name=tool_name,
                        arguments=args,
                    )
                )

        content = "\n".join(texts) if texts else None
        if tool_calls:
            return ModelResponse(
                request_id=request.request_id,
                provider_request_id=data.get("responseId"),
                stop_reason=ModelStopReason.TOOL_CALLS,
                content=content,
                tool_calls=tuple(tool_calls),
                usage=usage,
            )

        structured: dict[str, Any] | None = None
        if request.response_schema is not None and content:
            try:
                parsed = json.loads(content)
                if isinstance(parsed, dict):
                    structured = parsed
            except json.JSONDecodeError:
                structured = None

        return ModelResponse(
            request_id=request.request_id,
            provider_request_id=data.get("responseId"),
            stop_reason=ModelStopReason.FINAL,
            content=content,
            structured_output=structured,
            usage=usage,
        )

    def _invoke_sync(self, url: str, body: bytes, timeout: float) -> dict[str, Any]:
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                parsed: Any = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise ProviderError(
                        "Gemini response root was not a JSON object.",
                        code="MALFORMED_PROVIDER_RESPONSE",
                        category=ErrorCategory.HANDLER_FAILURE,
                        retryable=False,
                        provider_name=self._name,
                    )
                return parsed
        except urllib.error.HTTPError as exc:
            status = exc.code
            if status == 429:
                raise ProviderError(
                    f"Gemini rate limited request (HTTP {status}).",
                    code="RATE_LIMITED",
                    category=ErrorCategory.RATE_LIMIT,
                    retryable=True,
                    provider_name=self._name,
                ) from exc
            if status in {401, 403}:
                raise ProviderError(
                    f"Gemini authentication/authorization failed (HTTP {status}).",
                    code="AUTHENTICATION_FAILURE",
                    category=ErrorCategory.AUTHENTICATION_FAILURE,
                    retryable=False,
                    provider_name=self._name,
                ) from exc
            if status >= 500:
                raise ProviderError(
                    f"Gemini temporary service failure (HTTP {status}).",
                    code="PROVIDER_UNAVAILABLE",
                    category=ErrorCategory.TEMPORARY_SERVICE,
                    retryable=True,
                    provider_name=self._name,
                ) from exc
            raise ProviderError(
                f"Gemini request failed (HTTP {status}).",
                code="PROVIDER_REQUEST_ERROR",
                category=ErrorCategory.VALIDATION_FAILURE,
                retryable=False,
                provider_name=self._name,
            ) from exc
        except TimeoutError as exc:
            raise ProviderError(
                "Gemini request timed out.",
                code="PROVIDER_TIMEOUT",
                category=ErrorCategory.ATTEMPT_TIMEOUT,
                retryable=True,
                provider_name=self._name,
            ) from exc
        except urllib.error.URLError as exc:
            raise ProviderError(
                f"Gemini transport error: {exc.reason}",
                code="TRANSPORT_FAILURE",
                category=ErrorCategory.TRANSIENT_TRANSPORT,
                retryable=True,
                provider_name=self._name,
            ) from exc

    async def generate(self, request: ModelRequest) -> ModelResponse:
        if not self._api_key:
            raise ProviderError(
                "GEMINI_API_KEY is not configured in trusted runtime configuration.",
                code="MISSING_CREDENTIALS",
                category=ErrorCategory.AUTHENTICATION_FAILURE,
                retryable=False,
                provider_name=self._name,
            )
        url = f"{self._base_url}/{request.model}:generateContent?key={self._api_key}"
        payload = self._build_payload(request)
        body = json.dumps(payload).encode("utf-8")
        timeout = (
            request.timeout_seconds
            if request.timeout_seconds is not None
            else self._default_timeout_seconds
        )
        data = await asyncio.to_thread(self._invoke_sync, url, body, timeout)
        return self._parse_response(request, data)
