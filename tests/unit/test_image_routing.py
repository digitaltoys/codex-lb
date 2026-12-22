from types import SimpleNamespace

import pytest

from app.core.clients.proxy import ProxyResponseError
from app.core.openai import image_routing as routing


def test_selection(monkeypatch):
    names = ["gpt-5.5", "gpt-6.3-astra", "gpt-6.2-sol", "gpt-7", "gpt-image-3"]
    models = {n: SimpleNamespace(source_kind="subscription", raw={}) for n in names}
    registry = SimpleNamespace(
        get_snapshot=lambda: SimpleNamespace(models=models),
        plan_types_for_model=lambda n: {"plus"},
        is_suppressed_model=lambda n: n == "gpt-6.2-sol",
    )
    monkeypatch.setattr(routing, "get_model_registry", lambda: registry)
    monkeypatch.setenv("CODEX_LB_IMAGE_HOSTS", "auto")
    assert routing.hosts() == ("gpt-6.3-astra", "gpt-5.5")
    models["gpt-7"].raw["supports_image_generation"] = True
    assert routing.hosts()[0] == "gpt-7"
    monkeypatch.setenv("CODEX_LB_IMAGE_HOSTS", "gpt-6.1-terra")
    assert routing.hosts() == ("gpt-6.1-terra",)
    monkeypatch.setenv("CODEX_LB_IMAGE_AUTO", "1")
    monkeypatch.setattr(routing, "EXTRA_IMAGE_PRICES", {"gpt-image-3": object()})
    assert routing.image_default("gpt-image-2", None) == "gpt-image-3"
    assert routing.image_default("gpt-image-2", ["gpt-image-2"]) == "gpt-image-2"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,started,param,retry",
    [
        (400, False, "model", True),
        (400, True, "model", False),
        (403, False, "model", False),
        (400, False, "tools[0].model", False),
        (429, False, "model", False),
    ],
)
async def test_safe_retry(status, started, param, retry):
    seen = []

    async def stream(host):
        seen.append(host)
        if host == "first":
            if started:
                yield "data"
            raise ProxyResponseError(status, {"error": {"code": "model_not_supported", "param": param}})
        yield "ok"

    result = routing.route_stream(("first", "second"), "gpt-image-2", stream)
    if retry:
        assert [event async for event in result] == ["ok"]
        assert seen == ["first", "second"]
    else:
        with pytest.raises(ProxyResponseError):
            _ = [event async for event in result]
        assert seen == ["first"]


def test_default_only():
    body = b'{"error":{"code":"unsupported_model","param":"tools[0].model"}}'
    assert routing.retry_default(400, body, None, "gpt-image-3", "gpt-image-2")
    assert not routing.retry_default(400, body, "gpt-image-3", "gpt-image-3", "gpt-image-2")
    assert not routing.retry_default(500, body, None, "gpt-image-3", "gpt-image-2")


def test_only_exact_host_without_param():
    host = "gpt-6.3-astra"
    err = ProxyResponseError(
        400,
        {
            "error": {
                "code": "model_not_found",
                "message": f"The '{host}' model is not supported when using Codex with a ChatGPT account.",
            }
        },
    )
    assert routing.host_rejected(err, host)
    assert not routing.host_rejected(err, "gpt-6.2-sol")
