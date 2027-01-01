from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import List, Mapping, NamedTuple, Optional, Protocol, Tuple, cast

from app.provider.base import (
    LOCAL_QUEUE,
    BatchProvider,
    ModelCapabilities,
    Provider,
    ProviderInfo,
    UploadNotice,
)
from app.provider.google.provider import GeminiProvider
from app.transcription.local.provider import local_provider


class ProviderFactory(Protocol):
    info: ProviderInfo

    def capabilities(self) -> Mapping[str, ModelCapabilities]:
        ...

    def __call__(self, model: str, api_key: str, *, device: Optional[str] = None) -> Provider:
        ...

    def check_ready(self, model: str, api_key: str, *, device: Optional[str] = None) -> str:
        ...


class UnsupportedModelError(ValueError):
    pass


class UnsupportedInputError(UnsupportedModelError):
    pass


_factories: dict[str, ProviderFactory] = {"local": local_provider,
                                          "google": GeminiProvider}
_lock = threading.Lock()


def register(name: str, factory: Optional[ProviderFactory]) -> Optional[ProviderFactory]:
    key = name.lower()
    with _lock:
        previous = _factories.get(key)
        if factory is None:
            _factories.pop(key, None)
        else:
            _factories[key] = factory
    return previous


def _factory(provider: str) -> ProviderFactory:
    with _lock:
        factory = _factories.get((provider or "").lower())
    if factory is None:
        raise UnsupportedModelError(f"不支援的供應商：{provider}")
    return factory


@dataclass(frozen=True)
class ListedModel:
    model: str
    label: str
    capabilities: ModelCapabilities


@dataclass(frozen=True)
class ListedProvider:
    provider: str
    label: str
    requires_api_key: bool
    checks_transcribing_machine: bool
    upload_notice: Optional[UploadNotice]
    models: Tuple[ListedModel, ...]


def providers() -> List[ListedProvider]:
    with _lock:
        factories = list(_factories.items())
    return [_listed(name, factory.info, factory.capabilities()) for name, factory in factories]


def _listed(name: str, info: ProviderInfo,
            models: Mapping[str, ModelCapabilities]) -> ListedProvider:
    return ListedProvider(
        provider=name,
        label=info.label,
        requires_api_key=info.requires_api_key,
        checks_transcribing_machine=info.checks_transcribing_machine,
        upload_notice=info.upload_notice,
        models=tuple(ListedModel(model=model, label=info.model_labels.get(model, model),
                                 capabilities=capabilities)
                     for model, capabilities in models.items()
                     if model not in info.hidden_models),
    )


def provider_info(provider: str) -> ProviderInfo:
    return _factory(provider).info


def check_ready(provider: str, model: str, api_key: str = "", device: Optional[str] = None) -> str:
    model_capabilities(provider, model)
    return _factory(provider).check_ready(model, api_key, device=device)


def model_capabilities(provider: str, model: str) -> ModelCapabilities:
    capabilities = _factory(provider).capabilities().get(model)
    if capabilities is None:
        raise UnsupportedModelError(f"模型 {model} 不屬於供應商 {provider}")
    return capabilities


def runs_locally(provider: str, model: str) -> bool:
    try:
        return model_capabilities(provider, model).queue == LOCAL_QUEUE
    except UnsupportedModelError:
        return False


class CheckedRequest(NamedTuple):
    provider: str
    capabilities: ModelCapabilities


def check_request(provider: str, model: str, *, prompt: Optional[str] = None,
                  user_text: Optional[str] = None, batch: bool = False,
                  service_tier: Optional[str] = None) -> CheckedRequest:
    capabilities = model_capabilities(provider, model)
    if batch and not capabilities.supports_batch:
        raise UnsupportedModelError(f"模型 {model} 不支援批次")
    if service_tier == "flex" and not capabilities.supports_flex:
        raise UnsupportedModelError(f"模型 {model} 不支援 Flex，請改用標準")
    unsupported = [name for name, value, accepted in (
        ("提示詞", prompt, capabilities.accepts_prompt),
        ("使用者文稿", user_text, capabilities.accepts_user_text),
    ) if value and value.strip() and not accepted]
    if unsupported:
        raise UnsupportedInputError(
            f"模型 {model} 不支援{'與'.join(unsupported)}，請清空後再送出")
    return CheckedRequest(provider=provider.lower(), capabilities=capabilities)


def open_provider(provider: str, model: str, api_key: str = "", device: Optional[str] = None) -> Provider:
    model_capabilities(provider, model)
    return _factory(provider)(model, api_key, device=device)


def open_batch_provider(provider: str, model: str, api_key: str = "") -> BatchProvider:
    if not model_capabilities(provider, model).supports_batch:
        raise UnsupportedModelError(f"模型 {model} 不支援批次")
    return cast(BatchProvider, _factory(provider)(model, api_key))


def reopen_batch_provider(provider: str, model: str, api_key: str = "") -> BatchProvider:
    return cast(BatchProvider, _factory(provider)(model, api_key))
