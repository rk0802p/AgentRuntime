"""Explicit registry of trusted model provider adapters."""

from __future__ import annotations

from dataclasses import dataclass, field

from agentruntime.exceptions import WorkflowValidationError
from agentruntime.providers.base import ModelProvider, ProviderCapabilities


@dataclass(frozen=True, slots=True)
class RegisteredProvider:
    """Trusted registration entry for a model provider adapter."""

    name: str
    provider: ModelProvider
    version: str = "1.0.0"
    default_model: str = "default"
    capabilities: ProviderCapabilities = field(default_factory=ProviderCapabilities)


class ProviderRegistry:
    """Explicit registry preventing unknown or model-selected providers.

    Only trusted operator/developer code may register providers. Models and
    untrusted workflow inputs cannot register new providers, inject credentials,
    or redirect requests to arbitrary URLs.
    """

    def __init__(self) -> None:
        self._entries: dict[str, RegisteredProvider] = {}

    def register(
        self,
        name: str,
        provider: ModelProvider,
        *,
        version: str = "1.0.0",
        default_model: str = "default",
        capabilities: ProviderCapabilities | None = None,
    ) -> RegisteredProvider:
        """Register a trusted provider adapter under a unique ``name``."""
        if not name or not name.strip():
            raise WorkflowValidationError(
                "Provider name must be a non-empty string.",
                code="INVALID_PROVIDER_NAME",
            )
        if name in self._entries:
            raise WorkflowValidationError(
                f"Provider '{name}' is already registered.",
                code="DUPLICATE_PROVIDER",
                details={"provider": name},
            )
        caps = capabilities if capabilities is not None else provider.capabilities
        entry = RegisteredProvider(
            name=name,
            provider=provider,
            version=version,
            default_model=default_model,
            capabilities=caps,
        )
        self._entries[name] = entry
        return entry

    def get(self, name: str) -> RegisteredProvider:
        """Return the registered provider entry or raise ``WorkflowValidationError``."""
        if name not in self._entries:
            raise WorkflowValidationError(
                f"Unknown model provider '{name}'.",
                code="UNKNOWN_PROVIDER",
                details={"provider": name},
            )
        return self._entries[name]

    def names(self) -> frozenset[str]:
        """Return the immutable set of registered provider names."""
        return frozenset(self._entries.keys())

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name in self._entries
