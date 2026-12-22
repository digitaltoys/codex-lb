"""이미지 경로의 호스트 선택 및 최초 응답 이전의 안전한 대체."""

import json
import logging
import os
import re
from collections.abc import AsyncIterator, Callable

from app.core.clients.proxy import ProxyResponseError
from app.core.openai.model_registry import get_model_registry
from app.core.usage.pricing import EXTRA_IMAGE_PRICES

log = logging.getLogger(__name__)
_HOST = re.compile(r"gpt-(\d+)(?:\.(\d+))?(?:-(?:astra|terra|sol|luna))?")
_DEFAULTS = ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-astra", "gpt-6-sol", "gpt-5.6-sol", "gpt-5.5")


def version(name: str) -> tuple[int, int]:
    match = re.search(r"(\d+)(?:\.(\d+))?", name)
    return (int(match[1]), int(match[2] or 0)) if match else (0, 0)


def hosts() -> tuple[str, ...]:
    setting = os.getenv("CODEX_LB_IMAGE_HOSTS", "auto").strip()
    if setting != "auto":
        selected = tuple(dict.fromkeys(v.strip() for v in setting.split(",") if v.strip()))
        if selected and all(re.fullmatch(r"gpt-[0-9][a-z0-9.-]{0,63}", v) for v in selected):
            return selected
        raise ValueError("CODEX_LB_IMAGE_HOSTS")
    registry = get_model_registry()
    snapshot = registry.get_snapshot()
    if not snapshot:
        return ("gpt-5.5",)
    eligible = []
    for slug, model in snapshot.models.items():
        if not _HOST.fullmatch(slug) or registry.is_suppressed_model(slug):
            continue
        if model.source_kind != "subscription" or not registry.plan_types_for_model(slug):
            continue
        if model.raw.get("supports_image_generation") is False:
            continue
        if slug in _DEFAULTS or model.raw.get("supports_image_generation") is True:
            eligible.append(slug)
    if eligible:
        return tuple(sorted(eligible, key=version, reverse=True))
    # 빈 카탈로그에서 부트스트랩 경로만 유지한다.
    return ("gpt-5.5",) if not snapshot.models else ()


def image_default(default: str, allowed: list[str] | None) -> str:
    if os.getenv("CODEX_LB_IMAGE_AUTO", "0") != "1":
        return default
    registry = get_model_registry()
    snapshot = registry.get_snapshot()
    if not snapshot:
        return default
    choices = [
        slug
        for slug in EXTRA_IMAGE_PRICES
        if slug in snapshot.models
        and snapshot.models[slug].source_kind == "subscription"
        and not registry.is_suppressed_model(slug)
        and registry.plan_types_for_model(slug)
        and (not allowed or slug in allowed)
    ]
    return max([default, *choices], key=version)


def retry_default(status: int, body: bytes, requested: str | None, selected: str, default: str) -> bool:
    if requested is not None or selected == default or status not in (400, 404, 422):
        return False
    try:
        envelope = json.loads(body)
    except ValueError:
        return False
    error = envelope.get("error") if isinstance(envelope, dict) else None
    return (
        isinstance(error, dict)
        and error.get("param") in ("tools[0].model", "tools.0.model")
        and error.get("code") in ("model_not_found", "unsupported_model", "model_not_supported")
    )


async def route_stream(
    candidates: tuple[str, ...], image: str, open_stream: Callable[[str], AsyncIterator[str]]
) -> AsyncIterator[str]:
    for index, host in enumerate(candidates):
        started = False
        try:
            async for event in open_stream(host):
                if not started:
                    log.info("image stream host=%s image=%s", host, image)
                started = True
                yield event
            return
        except ProxyResponseError as exc:
            error = exc.payload.get("error") or {}
            code = error.get("code")
            if started or index + 1 == len(candidates) or not host_rejected(exc, host):
                raise
            log.warning("image host rejected host=%s image=%s code=%s", host, image, code)


def host_rejected(exc: ProxyResponseError, host: str) -> bool:
    if exc.status_code not in (400, 404, 422):
        return False
    error = exc.payload.get("error") or {}
    code = error.get("code")
    param = error.get("param")
    message = error.get("message") or ""
    if code in ("model_not_found", "unsupported_model", "model_not_supported"):
        return param == "model" or (not param and message.startswith(f"The '{host}' model is not supported "))
    if code in ("unsupported_tool", "tool_not_supported"):
        return param in ("tools", "tools[0]", "tools[0].type")
    return (
        code in (None, "invalid_request_error")
        and message.rstrip(".") == "Tool choice 'image_generation' not found in 'tools' parameter"
    )


def image_usage(captured: dict[str, object]) -> tuple[int, int, int] | None:
    input_tokens = captured.get("image_input_tokens")
    output_tokens = captured.get("image_output_tokens")
    cached = captured.get("image_cached_input_tokens", 0)
    if not isinstance(input_tokens, int) or not isinstance(output_tokens, int) or not isinstance(cached, int):
        return None
    if not 0 <= cached <= input_tokens or output_tokens < 0:
        return None
    return input_tokens, output_tokens, cached
