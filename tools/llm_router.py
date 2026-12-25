import re
import time
from dataclasses import dataclass
from typing import Literal

from openai import OpenAI

import config
from tools.logger import get_logger

log = get_logger("llm_router")

Profile = Literal["code", "fast", "design"]


@dataclass(frozen=True)
class Route:
    provider: str
    model: str
    base_url: str
    api_key: str
    timeout: float = 90.0
    extra_headers: dict | None = None


_cooldown_until: dict[str, float] = {}
_client_cache: dict[tuple[str, str, float], OpenAI] = {}

_THINK_RE = re.compile(r"<think>.*?</think>\s*", flags=re.DOTALL | re.IGNORECASE)


def _clean_output(text: str) -> str:
    """Strip chain-of-thought <think> blocks returned by reasoning models."""
    return _THINK_RE.sub("", (text or "")).strip()


def _extra_body_for(route: Route, max_tokens: int) -> dict | None:
    """Disable hidden reasoning tokens where they cause timeouts or empty replies."""
    if route.provider == "nvidia" and "nemotron" in route.model.lower():
        return {"chat_template_kwargs": {"enable_thinking": False}}
    if route.provider == "ollama" and max_tokens <= 2048:
        return {"reasoning_effort": "none"}
    return None


def _get_client(route: Route) -> OpenAI:
    key = (route.base_url, route.api_key[:12], route.timeout)
    client = _client_cache.get(key)
    if client is None:
        client = OpenAI(
            api_key=route.api_key,
            base_url=route.base_url,
            timeout=route.timeout,
            max_retries=0,
            default_headers=route.extra_headers or {},
        )
        _client_cache[key] = client
    return client


def _build_routes(profile: Profile = "code") -> list[Route]:
    routes: list[Route] = []

    nvidia_url = "https://integrate.api.nvidia.com/v1"
    groq_url = "https://api.groq.com/openai/v1"
    or_url = "https://openrouter.ai/api/v1"
    or_headers = {
        "HTTP-Referer": "https://github.com/LordOptimus01/ai-assistant",
        "X-Title": "J.A.R.V.I.S",
    }

    if profile == "fast":
        if config.GROQ_API_KEY:
            routes.append(Route("groq", "openai/gpt-oss-20b", groq_url, config.GROQ_API_KEY, timeout=45.0))
            routes.append(Route("groq", "openai/gpt-oss-120b", groq_url, config.GROQ_API_KEY, timeout=60.0))
        if config.NVIDIA_API_KEY:
            routes.append(Route("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", nvidia_url, config.NVIDIA_API_KEY, timeout=60.0))
        if config.OPENROUTER_API_KEY:
            routes.append(Route("openrouter", "openrouter/free", or_url, config.OPENROUTER_API_KEY, timeout=75.0, extra_headers=or_headers))
    elif profile == "design":
        # UI/Scrollytelling: strongest frontend models first, Groq as fast backup
        if config.OPENROUTER_API_KEY:
            routes.append(Route("openrouter", "z-ai/glm-5.3:free", or_url, config.OPENROUTER_API_KEY, timeout=110.0, extra_headers=or_headers))
            routes.append(Route("openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free", or_url, config.OPENROUTER_API_KEY, timeout=110.0, extra_headers=or_headers))
            routes.append(Route("openrouter", "openrouter/free", or_url, config.OPENROUTER_API_KEY, timeout=90.0, extra_headers=or_headers))
        if config.GROQ_API_KEY:
            routes.append(Route("groq", "openai/gpt-oss-120b", groq_url, config.GROQ_API_KEY, timeout=90.0))
        if config.NVIDIA_API_KEY:
            routes.append(Route("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", nvidia_url, config.NVIDIA_API_KEY, timeout=75.0))
    else:
        # Heavy codegen (Blender bpy, Unity C#, Unreal Python)
        if config.GROQ_API_KEY:
            routes.append(Route("groq", "openai/gpt-oss-120b", groq_url, config.GROQ_API_KEY, timeout=90.0))
        if config.NVIDIA_API_KEY:
            routes.append(Route("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", nvidia_url, config.NVIDIA_API_KEY, timeout=75.0))
        if config.OPENROUTER_API_KEY:
            routes.append(Route("openrouter", "openrouter/free", or_url, config.OPENROUTER_API_KEY, timeout=100.0, extra_headers=or_headers))
            routes.append(Route("openrouter", "z-ai/glm-5.3:free", or_url, config.OPENROUTER_API_KEY, timeout=110.0, extra_headers=or_headers))

    if config.OLLAMA_BASE_URL and config.OLLAMA_MODEL:
        routes.append(
            Route("ollama", config.OLLAMA_MODEL, config.OLLAMA_BASE_URL, "ollama", timeout=180.0)
        )

    return routes


def generate(
    prompt: str,
    *,
    system: str = "",
    profile: Profile = "code",
    temperature: float = 0.2,
    max_tokens: int = 8192,
    json_mode: bool = False,
) -> tuple[str, str]:
    """Send a prompt through the multi-provider failover chain.

    Returns:
        (response_text, route_label) e.g. ("<html>...</html>", "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b")
    """
    routes = _build_routes(profile=profile)
    if not routes:
        raise RuntimeError("No LLM providers configured in .env (NVIDIA, Groq, OpenRouter, or Ollama).")

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    now = time.monotonic()
    errors: list[str] = []

    for route in routes:
        route_id = f"{route.provider}:{route.model}"
        if _cooldown_until.get(route_id, 0.0) > now:
            continue

        try:
            client = _get_client(route)
            kwargs: dict = {
                "model": route.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            extra_body = _extra_body_for(route, max_tokens)
            if extra_body:
                kwargs["extra_body"] = extra_body

            t0 = time.monotonic()
            resp = client.chat.completions.create(**kwargs)
            raw = resp.choices[0].message.content or ""
            text = _clean_output(raw)
            if not text:
                raise ValueError("Model returned empty content.")

            elapsed = time.monotonic() - t0
            log.info("LLM Router OK | %s | %.1fs | %d chars", route_id, elapsed, len(text))
            return text, route_id

        except Exception as err:
            msg = str(err)
            short_err = msg.splitlines()[0][:140]
            errors.append(f"{route_id} -> {short_err}")
            log.warning("LLM Router failover | %s failed: %s", route_id, short_err)

            if "429" in msg or "rate" in msg.lower():
                _cooldown_until[route_id] = time.monotonic() + 60.0
            elif any(code in msg for code in ("401", "404", "410")) or "not found" in msg.lower():
                _cooldown_until[route_id] = time.monotonic() + 600.0

    raise RuntimeError("All LLM router providers failed:\n- " + "\n- ".join(errors))


def generate_text(
    prompt: str,
    *,
    system: str = "",
    profile: Profile = "code",
    temperature: float = 0.2,
    max_tokens: int = 8192,
    json_mode: bool = False,
) -> str:
    """Convenience wrapper that returns only the generated text."""
    text, _ = generate(
        prompt,
        system=system,
        profile=profile,
        temperature=temperature,
        max_tokens=max_tokens,
        json_mode=json_mode,
    )
    return text


def _self_test() -> None:
    """Verify every configured provider passes (testing fallback models if the first is busy)."""
    print("\n=== J.A.R.V.I.S LLM Router Self-Test ===")
    by_provider: dict[str, list[Route]] = {}
    for r in _build_routes("code") + _build_routes("fast"):
        bucket = by_provider.setdefault(r.provider, [])
        if all(existing.model != r.model for existing in bucket):
            bucket.append(r)

    for provider, routes in by_provider.items():
        passed = False
        for route in routes:
            label = f"{provider:10s} | {route.model}"
            t0 = time.monotonic()
            try:
                test_route = Route(
                    route.provider,
                    route.model,
                    route.base_url,
                    route.api_key,
                    timeout=20.0,
                    extra_headers=route.extra_headers,
                )
                client = _get_client(test_route)
                kwargs: dict = {
                    "model": route.model,
                    "messages": [{"role": "user", "content": "Reply with ONLY the word READY."}],
                    "max_tokens": 64,
                    "temperature": 0.0,
                }
                extra_body = _extra_body_for(route, 64)
                if extra_body:
                    kwargs["extra_body"] = extra_body

                resp = client.chat.completions.create(**kwargs)
                reply = _clean_output(resp.choices[0].message.content or "")[:30]
                dt = time.monotonic() - t0
                print(f"  [PASS] {label:50s} ({dt:.2f}s) -> {reply!r}")
                passed = True
                break
            except Exception as err:
                dt = time.monotonic() - t0
                print(f"  [FAIL] {label:50s} ({dt:.2f}s) -> {str(err).splitlines()[0][:95]}")
        if not passed:
            print(f"  [WARN] All tested routes failed for {provider}")
    print("========================================\n")


if __name__ == "__main__":
    _self_test()