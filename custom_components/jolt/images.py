"""Device hero images: assets, model matcher, versioned URLs, serve view.

The four device renders ship with the integration (byte-identical copies of
the frontend's ``optimized/`` assets — the mirror pair is
``frontend/src/device-images.ts`` ↔ this module). The frontend inlines them
into its card bundle; the integration serves the same bytes so any consumer
(device registries with a picture field once HA has one, dashboards,
automations) can reference them over HTTP.

Provenance: the Orin Nano / AGX Orin / AGX Thor renders come from
``github.com/NVIDIA-AI-IOT/jetson-ai-lab`` (license and attribution in
``NOTICE``); the DGX Spark render is original.

**Mirrored semantics** (frontend ``device-images.ts``, kept in sync by
convention — a single source across repos would be over-engineering):

- the slug space: lowercase, NFKD-normalized, every non-alphanumeric run
  collapsed to ``_``;
- the ordered contains-match, most-specific family first:
  ``thor`` → ``dgx|spark`` → ``agx_orin|agx.*orin`` → ``orin_nano|nano``;
- no asset for Orin NX (or any unknown model) ⇒ ``None`` — never fabricated.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import unicodedata
from pathlib import Path
from typing import Final

from aiohttp import web
from homeassistant.core import HomeAssistant
from homeassistant.helpers.http import HomeAssistantView

_LOGGER = logging.getLogger(__name__)

DOMAIN: Final = "jolt"

#: The asset directory (shipped read-only inside the package).
ASSETS_DIR: Final = Path(__file__).parent / "assets" / "device-images"

#: The URL prefix the serve view answers under.
IMAGES_URL_PREFIX: Final = "/jolt/images"

#: Immutable because every URL carries its content version (see ``image_urls``).
_CACHE_HEADER: Final = "public, max-age=31536000, immutable"

#: Strict shape of a servable name (defense in depth: no traversal, no dot).
_IMAGE_NAME_RE: Final = re.compile(r"^[a-z0-9_]+\.png$")

# ----------------------------------------------------------------- matcher --

# The frontend's MATCHERS table, same order and same patterns — the mirror
# pair documented at the top of this module.
_MATCHERS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("agx_thor", re.compile(r"thor")),
    ("dgx_spark", re.compile(r"dgx|spark")),
    ("agx_orin", re.compile(r"agx_orin|agx.*orin")),
    ("orin_nano", re.compile(r"orin_nano|nano")),
)


def slugify(text: str | None) -> str:
    """Lowercase, non-alphanumerics → underscores (the frontend's slug space)."""
    return re.sub(
        r"[^a-z0-9]+", "_", unicodedata.normalize("NFKD", (text or "").lower())
    )


def match_device_image(*sources: str | None) -> str | None:
    """The matched asset basename for the joined sources, or ``None``.

    Ordered contains-match over the slugified join of every provided source
    (device name, model, config title — the frontend feeds exactly those
    three). ``None`` means "no asset" — the caller keeps its own fallback
    and never fabricates an image.
    """
    slug = slugify(" ".join(source for source in sources if source))
    if not slug.strip("_"):
        return None
    for basename, pattern in _MATCHERS:
        if pattern.search(slug):
            return basename
    return None


# ------------------------------------------------------------- versioning --


def file_digest(path: Path) -> str:
    """The first 8 hex chars of the file's md5 — the per-file version."""
    return hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest()[:8]


def image_urls(manifest_version: str) -> dict[str, str]:
    """``{basename: versioned URL}`` for every asset present at setup time.

    The query carries ``<manifest version>-<file md5[:8]>`` so a changed
    render (or integration version) changes the URL — the cache-bust pair
    the immutable header rides on.
    """
    if not ASSETS_DIR.is_dir():
        return {}
    urls: dict[str, str] = {}
    for path in sorted(ASSETS_DIR.glob("*.png")):
        urls[path.name] = (
            f"{IMAGES_URL_PREFIX}/{path.name}?v={manifest_version}-{file_digest(path)}"
        )
    return urls


def manifest_version() -> str:
    """The integration's manifest ``version`` (the URL-version prefix)."""
    try:
        manifest = json.loads(
            (Path(__file__).parent / "manifest.json").read_text(encoding="utf-8")
        )
    except OSError, json.JSONDecodeError:
        return "0"
    version = manifest.get("version")
    return version if isinstance(version, str) else "0"


# ------------------------------------------------------------------- view --


def resolve_asset(name: str) -> Path | None:
    """The asset path for a requested name, or ``None`` (clean 404).

    Strict whitelist first, then resolve-containment — a crafted name can
    never escape the asset directory.
    """
    if not _IMAGE_NAME_RE.fullmatch(name):
        return None
    root = ASSETS_DIR.resolve()
    path = (ASSETS_DIR / name).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return None
    return path if path.is_file() else None


class DeviceImageView(HomeAssistantView):
    """Serve one device hero image (read-only, public product render).

    ``requires_auth = False``: the images are non-sensitive product renders
    meant for ``<img>``/panel fetches that carry no HA token. Unknown or
    crafted names answer a clean 404; the bytes come off the event loop.
    """

    url = f"{IMAGES_URL_PREFIX}/{{name}}"
    name = "jolt:device-images"
    requires_auth = False

    async def get(self, request: web.Request, name: str) -> web.Response:
        """Return the named asset with the immutable cache header.

        HA's view wrapper invokes handlers with ``**request.match_info`` —
        ``name`` is the URL placeholder, never a free-form parameter.
        """
        path = await asyncio.to_thread(resolve_asset, name)
        if path is None:
            return web.Response(status=404)
        data = await asyncio.to_thread(path.read_bytes)
        return web.Response(
            body=data,
            content_type="image/png",
            headers={"Cache-Control": _CACHE_HEADER},
        )


# ------------------------------------------------------------- registration --

_ROUTED_KEY: Final = f"{DOMAIN}_images_routed"


def _image_urls_sync() -> dict[str, str]:
    """Build the versioned image URL map (filesystem work; call off-loop)."""
    return image_urls(manifest_version())


async def async_register_image_routes(hass: HomeAssistant) -> None:
    """Register the serve view once per HA process; degrade, never break.

    Called from the integration's ``async_setup`` (the config-entry flow
    drives ``async_setup_component`` for the domain, so the http component
    is up by then). A missing asset directory, or a host without the http
    component (unit-test harnesses), degrades to no route — setup is
    never affected. All filesystem probes/hashing run in the executor so
    HA's event-loop blocking detector stays quiet.
    """
    if hass.data.get(_ROUTED_KEY):
        return
    if not await asyncio.to_thread(ASSETS_DIR.is_dir):
        _LOGGER.info("device image assets absent — image route not registered")
        return
    http = getattr(hass, "http", None)
    if http is None:
        _LOGGER.debug("http component absent — image route deferred")
        return
    http.register_view(DeviceImageView())
    hass.data[_ROUTED_KEY] = True
    urls = await asyncio.to_thread(_image_urls_sync)
    _LOGGER.debug(
        "serving device images: %s",
        ", ".join(f"{name} @ {url.rsplit('?v=', 1)[-1]}" for name, url in urls.items()),
    )
