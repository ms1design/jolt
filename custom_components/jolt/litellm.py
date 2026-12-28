"""LiteLLM pricing read: ``GET /v1/model/info`` -> deployments.

The cloud-side price for the token-economics sensors comes from the LiteLLM
proxy itself: every deployment carries its per-token prices in
``model_info`` (``input_cost_per_token`` / ``output_cost_per_token`` /
``cache_read_input_token_cost`` / ``cache_creation_input_token_cost``) and
its upstream in
``litellm_params.api_base`` / ``litellm_params.model``. The proxy URL is
never hardcoded — the integration polls the **detected** litellm server
(kind from the services scan, port from its record) on the device host, at
the services cadence.

Local attribution: a deployment counts toward THIS device only when its
``api_base`` host is the device itself (the telemetry ``board.ip`` value the
agent serves) or — for loopback upstreams — the loopback belongs to this
device's proxy/engine mapping (resolved via proxy host or the detected local
engine ports); other hosts ride the attributes only.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

import aiohttp

_LOGGER = logging.getLogger(__name__)

MODEL_INFO_ENDPOINT = "/v1/model/info"

# api_base hosts that mean "the proxy's own host" when spelled differently.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "0.0.0.0"})

# LiteLLM provider prefixes carried by ``litellm_params.model``. Only these
# are stripped for identity comparison — model org paths (``LiquidAI/...``)
# keep their slash (an unknown first segment is an org, not a provider).
_PROVIDER_PREFIXES = frozenset(
    {
        "anthropic",
        "anyscale",
        "azure",
        "azure_ai",
        "bedrock",
        "bedrock_converse",
        "cerebras",
        "codestral",
        "cohere",
        "custom_openai",
        "databricks",
        "deepseek",
        "elevenlabs",
        "fireworks_ai",
        "gemini",
        "google",
        "groq",
        "hf",
        "hosted_vllm",
        "huggingface",
        "infinity",
        "jina_ai",
        "litellm_proxy",
        "llama.cpp",
        "llama_cpp",
        "llamacpp",
        "lm_studio",
        "lmstudio",
        "mistral",
        "nvidia_nim",
        "ollama",
        "ollama_chat",
        "openai",
        "openrouter",
        "perplexity",
        "predibase",
        "replicate",
        "sagemaker",
        "text-completion-openai",
        "together_ai",
        "triton",
        "tensorfold",
        "vertex_ai",
        "voyage",
        "voyage_ai",
        "vllm",
        "xai",
        "deepgram",
        "cartesia",
        "playai",
    }
)

# Quantization / GGUF / deployment suffixes stripped for identity matching.
_QUANT_TOKEN = (
    r"(?:i?q\d+(?:_[a-z0-9]+)*|f16|fp16|bf16|fp8|f32|awq|gptq|gguf|ggml|"
    r"int[48]|[248]bit)"
)
_TRAILING_SUFFIX_RE = re.compile(
    rf"(?:[-_.](?:{_QUANT_TOKEN}|derisked|derisk|abliterated))+$",
    re.IGNORECASE,
)
_DISPLAY_SUFFIX_RE = re.compile(
    r"(?:[-_.](?:derisked|abliterated))+$",
    re.IGNORECASE,
)
_QUANT_TOKEN_RE = re.compile(rf"^{_QUANT_TOKEN}$", re.IGNORECASE)

# TTS/STT markers in model_info.mode or model identifiers.
_NON_LLM_NAME_RE = re.compile(
    r"(?i)(?:^|[/_.:\-])(?:tts|stt|whisper|speech|transcrib\w*|"
    r"audio[_\-]?(?:speech|transcription))(?=$|[/_.:\-])"
)
_NON_LLM_MODE_MARKERS = ("audio", "tts", "stt", "speech", "transcri", "whisper")


def _strip_suffixes(model_id: str) -> str:
    """Strip GGUF/quant/known deployment suffixes, preserving case."""
    text = model_id.strip()
    if not text:
        return ""
    if text.lower().endswith(".gguf"):
        text = text[:-5]
    if ":" in text:
        head, tail = text.rsplit(":", 1)
        if _QUANT_TOKEN_RE.match(tail.strip()):
            text = head
    while True:
        match = _TRAILING_SUFFIX_RE.search(text)
        if match is None or match.start() <= 0:
            break
        text = text[: match.start()]
    return text


def strip_display_suffixes(model_id: str) -> str:
    """Strip display-only deployment suffixes from an engine model ID.

    Only the display markers (``-DERISKED`` / ``-ABLITERATED``,
    case-insensitive, repeated allowed) are removed; the rest of the name
    and its case are preserved. This is a DISPLAY helper — identity and
    matching keys never come from it.
    """
    text = model_id.strip()
    if not text:
        return ""
    match = _DISPLAY_SUFFIX_RE.search(text)
    if match is not None and match.start() > 0:
        text = text[: match.start()].rstrip()
    return text


def strip_provider_prefix(model_id: str) -> str:
    """Strip a known LiteLLM provider prefix (``hosted_vllm/x`` -> ``x``)."""
    if "/" not in model_id:
        return model_id
    prefix, rest = model_id.split("/", 1)
    if prefix.strip().lower() in _PROVIDER_PREFIXES:
        return rest
    return model_id


def normalize_model_id(model_id: str) -> str:
    """Canonical lower-case identity for matching (provider/suffix-aware)."""
    stripped = strip_provider_prefix(model_id.strip())
    return _strip_suffixes(stripped).lower()


def _model_identity_variants(model_id: object) -> tuple[frozenset[str], frozenset[str]]:
    """Full + basename identity keys for one raw identifier."""
    if not isinstance(model_id, str) or not model_id.strip():
        return frozenset(), frozenset()
    raw = model_id.strip()
    full: set[str] = set()
    for form in (raw, strip_provider_prefix(raw)):
        norm = normalize_model_id(form)
        if norm:
            full.add(norm)
    bases = frozenset(key.rsplit("/", 1)[-1] for key in full)
    return frozenset(full), bases


def _non_llm_identity(mode: str | None, names: Sequence[str]) -> bool:
    """True for TTS/STT entries (out of scope for LLM accounting)."""
    if isinstance(mode, str) and mode.strip():
        lowered = mode.strip().lower()
        if any(marker in lowered for marker in _NON_LLM_MODE_MARKERS):
            return True
    for name in names:
        if not isinstance(name, str) or not name.strip():
            continue
        if _NON_LLM_NAME_RE.search(name.strip()):
            return True
        stripped = strip_provider_prefix(name.strip())
        if _NON_LLM_NAME_RE.search(stripped):
            return True
    return False


@dataclass(frozen=True, slots=True)
class DeploymentPrice:
    """One LiteLLM deployment's price + upstream (USD per token)."""

    model_name: str
    api_base: str
    input_cost_per_token: float | None
    output_cost_per_token: float | None
    cache_read_input_token_cost: float | None
    cache_creation_input_token_cost: float | None = None
    upstream_model: str = ""
    aliases: tuple[str, ...] = ()
    mode: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.aliases, tuple):
            object.__setattr__(self, "aliases", tuple(self.aliases))

    @property
    def usd_per_mtok_in(self) -> float | None:
        return _per_million(self.input_cost_per_token)

    @property
    def usd_per_mtok_out(self) -> float | None:
        return _per_million(self.output_cost_per_token)

    @property
    def usd_per_mtok_cache(self) -> float | None:
        """The effective KV-cache-read price (USD/1M).

        Returns ``cache_read_input_token_cost`` when declared, including an
        explicit ``0.0`` (a subnormal rate underflowing to ``0.0`` counts as
        a declared zero); falls back to the per-new-input-token price when
        the field is absent or scales to a non-finite value (overflow),
        matching LiteLLM's cost calculator for deployments without a
        cache-read rate. ``None`` only when both are absent.
        """
        declared = _per_million(self.cache_read_input_token_cost)
        return declared if declared is not None else self.usd_per_mtok_in

    @property
    def usd_per_mtok_cache_creation(self) -> float | None:
        """The effective KV-cache-creation price (USD/1M).

        Returns ``cache_creation_input_token_cost`` when declared, including
        an explicit ``0.0`` (a subnormal rate underflowing to ``0.0`` counts
        as a declared zero); falls back to the per-new-input-token price
        when the field is absent or scales to a non-finite value (overflow).
        ``None`` only when both are absent.
        """
        declared = _per_million(self.cache_creation_input_token_cost)
        return declared if declared is not None else self.usd_per_mtok_in

    @property
    def canonical_name(self) -> str:
        """Stable row identity: upstream stripped of provider/suffixes."""
        source = self.upstream_model or self.model_name
        stripped = strip_provider_prefix(source.strip())
        display = _strip_suffixes(stripped)
        return display or source

    @property
    def identity_key(self) -> str:
        """Normalized canonical identity used to dedupe alias deployments."""
        source = self.upstream_model or self.model_name
        return normalize_model_id(source) or normalize_model_id(self.model_name)

    @property
    def endpoint(self) -> str:
        """Normalized ``host:port`` of the upstream ``api_base`` ("" if none)."""
        host = _api_base_host(self.api_base)
        if host is None:
            return ""
        port = _api_base_port(self.api_base)
        return f"{host.lower()}:{port}" if port is not None else host.lower()

    @property
    def api_base_port(self) -> int | None:
        return _api_base_port(self.api_base)

    @property
    def is_llm(self) -> bool:
        """False for TTS/STT deployments (excluded from LLM accounting)."""
        return not _non_llm_identity(
            self.mode,
            (self.model_name, self.upstream_model, *self.aliases),
        )

    def identity_variants(self) -> tuple[frozenset[str], frozenset[str]]:
        """Full path identities + basenames for matching engine model IDs."""
        full: set[str] = set()
        bases: set[str] = set()
        for raw in (self.model_name, self.upstream_model, *self.aliases):
            raw_full, raw_bases = _model_identity_variants(raw)
            full.update(raw_full)
            bases.update(raw_bases)
        return frozenset(full), frozenset(bases)

    def match_score(self, model_id: str) -> int:
        """0 = no match, 3 = exact canonical path, 2 = basename-only match."""
        engine_full, engine_bases = _model_identity_variants(model_id)
        if not engine_full:
            return 0
        dep_full, dep_bases = self.identity_variants()
        if not dep_full:
            return 0
        if engine_full & dep_full:
            return 3
        # Basename fallback only when at least one side is unqualified — two
        # explicit but different org paths (orgA/model vs orgB/model) are
        # different models, not a basename alias.
        engine_has_org = any("/" in key for key in engine_full)
        dep_has_org = any("/" in key for key in dep_full)
        if not engine_has_org or not dep_has_org:
            if (
                (engine_full & dep_bases)
                or (engine_bases & dep_full)
                or (engine_bases & dep_bases)
            ):
                return 2
        return 0

    def local_to(
        self,
        device_ip: str | None,
        *,
        proxy_host: str | None = None,
        proxy_is_local: bool | None = None,
        local_ports: Collection[int] = (),
    ) -> bool:
        """True when this deployment's upstream runs on the device itself.

        Loopback ``api_base`` is local when the proxy itself runs on this
        device: ``proxy_is_local`` true means local without a port check; when
        it is unknown, a known ``proxy_host`` is matched the same way. Only
        when both are unknown does the legacy fallback require the upstream
        port to match one of the local engine ports (and defaults to local
        when no ports are known).
        """
        host = _api_base_host(self.api_base)
        if host is None:
            return False
        host_l = host.lower()
        if host_l in LOOPBACK_HOSTS:
            if proxy_is_local is False:
                return False
            if proxy_is_local is True:
                return True
            if proxy_host is not None:
                proxy = proxy_host.strip().lower()
                if proxy in LOOPBACK_HOSTS:
                    return True
                return device_ip is not None and proxy == device_ip.strip().lower()
            if local_ports:
                port = _api_base_port(self.api_base)
                return port is not None and port in local_ports
            return True
        return device_ip is not None and host_l == device_ip.strip().lower()


def _per_million(cost_per_token: float | None) -> float | None:
    if cost_per_token is None:
        return None
    scaled = cost_per_token * 1_000_000.0
    return scaled if math.isfinite(scaled) else None


def _number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:
            return None
        return number if math.isfinite(number) else None
    return None


def _api_base_host(api_base: object) -> str | None:
    if not isinstance(api_base, str) or not api_base:
        return None
    try:
        return urlsplit(api_base).hostname
    except ValueError:
        return None


def _api_base_port(api_base: object) -> int | None:
    if not isinstance(api_base, str) or not api_base:
        return None
    try:
        port = urlsplit(api_base).port
    except ValueError:
        return None
    return port


def _alias_strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [item for item in value if isinstance(item, str) and item.strip()]
    if isinstance(value, Mapping):
        return [
            item for item in value.values() if isinstance(item, str) and item.strip()
        ]
    return []


def parse_model_info(payload: object) -> tuple[DeploymentPrice, ...]:
    """Validate a ``/v1/model/info`` body into deployment prices.

    Malformed entries are skipped (the proxy is the validator; this is the
    defensive mirror). ``data`` may be a list (proxy shape) — anything else
    yields an empty tuple. Alias entries pointing at the same upstream
    model + endpoint are deduplicated (aliases carried together); TTS/STT
    entries are excluded from the LLM pricing rows.
    """
    if not isinstance(payload, Mapping):
        return ()
    entries = payload.get("data")
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        return ()
    grouped: dict[tuple[str, str], dict[str, object]] = {}
    order: list[tuple[str, str]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        model_name = entry.get("model_name")
        if not isinstance(model_name, str) or not model_name:
            continue
        params = entry.get("litellm_params")
        model_info = entry.get("model_info")
        params_map = params if isinstance(params, Mapping) else {}
        info = model_info if isinstance(model_info, Mapping) else {}
        api_base = params_map.get("api_base")
        api_base_text = api_base if isinstance(api_base, str) else ""
        upstream_value = (
            params_map.get("model")
            or info.get("model")
            or info.get("upstream_model")
            or entry.get("upstream_model")
        )
        upstream_model = (
            upstream_value.strip()
            if isinstance(upstream_value, str) and upstream_value.strip()
            else ""
        )
        mode_value = info.get("mode", entry.get("mode", params_map.get("mode")))
        mode = (
            mode_value.strip() if isinstance(mode_value, str) and mode_value else None
        )
        names: list[str] = [model_name]
        for container in (info, entry, params_map):
            for alias_key in ("aliases", "alias", "model_aliases"):
                for alias in _alias_strings(container.get(alias_key)):
                    if alias not in names:
                        names.append(alias)
        if _non_llm_identity(mode, [*names, upstream_model]):
            continue
        source = upstream_model or model_name
        canonical_key = normalize_model_id(source) or normalize_model_id(model_name)
        endpoint = _endpoint_key(api_base_text)
        group_key = (canonical_key, endpoint)
        input_cost = _number(info.get("input_cost_per_token"))
        output_cost = _number(info.get("output_cost_per_token"))
        cache_cost = _number(info.get("cache_read_input_token_cost"))
        cache_creation_cost = _number(info.get("cache_creation_input_token_cost"))
        existing = grouped.get(group_key)
        if existing is None:
            grouped[group_key] = {
                "model_name": model_name,
                "api_base": api_base_text,
                "upstream_model": upstream_model,
                "aliases": names,
                "mode": mode,
                "input": input_cost,
                "output": output_cost,
                "cache": cache_cost,
                "cache_creation": cache_creation_cost,
            }
            order.append(group_key)
            continue
        existing_aliases = existing["aliases"]
        assert isinstance(existing_aliases, list)
        for alias in names:
            if alias not in existing_aliases:
                existing_aliases.append(alias)
        if existing["input"] is None and input_cost is not None:
            existing["input"] = input_cost
        if existing["output"] is None and output_cost is not None:
            existing["output"] = output_cost
        if existing["cache"] is None and cache_cost is not None:
            existing["cache"] = cache_cost
        if existing["cache_creation"] is None and cache_creation_cost is not None:
            existing["cache_creation"] = cache_creation_cost
        if not existing["upstream_model"] and upstream_model:
            existing["upstream_model"] = upstream_model
    prices: list[DeploymentPrice] = []
    for group_key in order:
        row = grouped[group_key]
        names_value = row["aliases"]
        assert isinstance(names_value, list)
        prices.append(
            DeploymentPrice(
                model_name=str(row["model_name"]),
                api_base=str(row["api_base"]),
                input_cost_per_token=_number(row["input"]),
                output_cost_per_token=_number(row["output"]),
                cache_read_input_token_cost=_number(row["cache"]),
                cache_creation_input_token_cost=_number(row["cache_creation"]),
                upstream_model=str(row["upstream_model"]),
                aliases=tuple(str(name) for name in names_value),
                mode=row["mode"] if isinstance(row["mode"], str) else None,
            )
        )
    return tuple(prices)


def _endpoint_key(api_base: str) -> str:
    host = _api_base_host(api_base)
    if host is None:
        return ""
    port = _api_base_port(api_base)
    return f"{host.lower()}:{port}" if port is not None else host.lower()


async def fetch_model_info(
    session: aiohttp.ClientSession,
    *,
    host: str,
    port: int,
    key: str,
    timeout: aiohttp.ClientTimeout,
) -> tuple[DeploymentPrice, ...] | None:
    """Poll one proxy's ``/v1/model/info``; ``None`` on any failure.

    The admin key rides as a bearer token; a rejected key (401/403), a
    non-200 or a transport failure all degrade to ``None`` — the caller
    retains its last-known pricing (or renders cloud unknown if none was
    ever fetched) instead of guessing.
    """
    url = f"http://{host}:{port}{MODEL_INFO_ENDPOINT}"
    try:
        async with session.get(
            url, headers={"Authorization": f"Bearer {key}"}, timeout=timeout
        ) as resp:
            if resp.status != 200:
                _LOGGER.debug("litellm model info HTTP %s on %s", resp.status, url)
                return None
            try:
                payload = await resp.json(content_type=None)
            except aiohttp.ClientError, ValueError:
                return None
    except aiohttp.ClientError, TimeoutError, OSError:
        return None
    return parse_model_info(payload)
