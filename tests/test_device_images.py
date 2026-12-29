"""Device hero images: the mirrored matcher, the versioned
URL builder, and the serve route.

The matcher matrix mirrors the frontend's ``device-images.ts`` test cases
(same slug space, same ordered contains-match, Orin NX ⇒ no asset). The
route tests use the unauthenticated client — the view is a public product
render endpoint by design.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from homeassistant.components import http as http_component
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.jolt import async_setup
from custom_components.jolt import images as images_module
from custom_components.jolt.images import (
    IMAGES_URL_PREFIX,
    async_register_image_routes,
    file_digest,
    image_urls,
    match_device_image,
    resolve_asset,
)

# ---------------------------------------------------------------- matcher --


@pytest.mark.parametrize(
    ("sources", "expected"),
    [
        # the four asset families (frontend matrix cases)
        (
            ("NVIDIA Jetson AGX Thor (Developer kit)",),
            "agx_thor",
        ),
        (("p3834-0008 NVIDIA Jetson AGX Thor (Developer kit)", "NVIDIA"), "agx_thor"),
        (("DGX Spark",), "dgx_spark"),
        (("NVIDIA DGX Spark",), "dgx_spark"),
        (("NVIDIA Jetson AGX Orin 64GB",), "agx_orin"),
        (("Jetson AGX Orin",), "agx_orin"),
        (("NVIDIA Jetson Orin Nano (Developer kit)",), "orin_nano"),
        # priority: the specific families win over the generic ones
        (("AGX Thor",), "agx_thor"),
        # Orin NX has no asset ⇒ null (the caller keeps its silhouette)
        (("NVIDIA Jetson Orin NX 16GB",), None),
        # empty / absent sources never fabricate
        ((), None),
        (("",), None),
        ((None,), None),
        # slug-space fidelity: punctuation collapses like the frontend's
        (("NVIDIA Jetson AGX Thor — Developer Kit",), "agx_thor"),
    ],
)
def test_matcher_matrix(sources: tuple[str | None, ...], expected: str | None) -> None:
    assert match_device_image(*sources) == expected


def test_matcher_joins_sources_like_the_frontend() -> None:
    """The frontend feeds (device name, device model, config title) — the
    join must see every source, not just the first."""
    joined = match_device_image(None, "NVIDIA Jetson AGX Thor", "config title")
    assert joined == "agx_thor"
    assert match_device_image("Spark", None, None) == "dgx_spark"


# ------------------------------------------------------------- versioning --


def test_frontend_mirror_is_byte_identical() -> None:
    """The frontend ``optimized/`` copies and the integration's served assets
    are the same bytes — the mirror is by convention, this pins it. The
    runtime needs both (the card bundle inlines its copies; HA installs only
    ``custom_components/jolt``), but never two truths."""
    repo_root = Path(__file__).resolve().parent.parent
    frontend = repo_root / "frontend" / "src" / "assets" / "devices" / "optimized"
    served = Path(images_module.__file__).parent / "assets" / "device-images"
    for asset in sorted(served.glob("*.png")):
        twin = frontend / asset.name
        assert twin.exists(), f"frontend mirror missing: {twin.name}"
        assert twin.read_bytes() == asset.read_bytes(), asset.name
    # and nothing stale on the frontend side
    for asset in sorted(frontend.glob("*.png")):
        assert (served / asset.name).exists(), f"integration copy missing: {asset.name}"


def test_image_urls_carry_version_and_digest() -> None:
    urls = image_urls("1.2.3")
    assert set(urls) == {
        "agx_orin.png",
        "agx_thor.png",
        "dgx_spark.png",
        "orin_nano.png",
    }
    for name, url in urls.items():
        assert url.startswith(f"{IMAGES_URL_PREFIX}/{name}?v=1.2.3-")
        digest = url.rsplit("?v=1.2.3-", 1)[1]
        assert digest == file_digest(images_module.ASSETS_DIR / name)
        assert len(digest) == 8


def test_image_urls_missing_dir_degrades(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(images_module, "ASSETS_DIR", tmp_path / "absent")
    assert image_urls("1.0.0") == {}


def test_resolve_asset_whitelist_and_containment() -> None:
    assert resolve_asset("agx_thor.png") is not None
    assert resolve_asset("Agx_Thor.png") is None  # case
    assert resolve_asset("agx_thor.txt") is None  # extension
    assert resolve_asset("../secret.png") is None  # traversal
    assert resolve_asset("agx thor.png") is None  # space


# ------------------------------------------------------------------ route --


async def test_route_serves_png_with_immutable_cache(
    hass: HomeAssistant, hass_client_no_auth: Any
) -> None:
    assert await async_setup_component(hass, http_component.DOMAIN, {})
    await async_register_image_routes(hass)
    client = await hass_client_no_auth()
    resp = await client.get(f"{IMAGES_URL_PREFIX}/agx_thor.png")
    assert resp.status == 200
    assert resp.headers["Content-Type"] == "image/png"
    assert resp.headers["Cache-Control"] == "public, max-age=31536000, immutable"
    body = await resp.read()
    assert body == (images_module.ASSETS_DIR / "agx_thor.png").read_bytes()


async def test_route_404s_unknown_and_crafted_names(
    hass: HomeAssistant, hass_client_no_auth: Any
) -> None:
    assert await async_setup_component(hass, http_component.DOMAIN, {})
    await async_register_image_routes(hass)
    client = await hass_client_no_auth()
    assert (await client.get(f"{IMAGES_URL_PREFIX}/nope.png")).status == 404
    assert (await client.get(f"{IMAGES_URL_PREFIX}/agx_thor.txt")).status == 404
    assert (await client.get(f"{IMAGES_URL_PREFIX}/AGX_THOR.PNG")).status == 404


# ---------------------------------------------------------- registration --


class _FakeHttp:
    """Minimal stand-in for the http component's app registrar."""

    def __init__(self) -> None:
        self.views: list[Any] = []

    def register_view(self, view: Any) -> None:
        self.views.append(view)


async def test_register_is_idempotent_and_flags(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakeHttp()
    hass.http = fake  # type: ignore[attr-defined] — the component sets it dynamically
    await async_register_image_routes(hass)
    assert hass.data[images_module._ROUTED_KEY] is True
    assert len(fake.views) == 1
    await async_register_image_routes(hass)  # once per process, never twice
    assert len(fake.views) == 1


async def test_missing_assets_dir_degrades_setup(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(images_module, "ASSETS_DIR", tmp_path / "absent")
    assert await async_setup(hass, {}) is True
    assert not hass.data.get(images_module._ROUTED_KEY)


async def test_async_setup_without_http_is_clean(hass: HomeAssistant) -> None:
    """The unit harness has no http component — setup succeeds, no route."""
    assert await async_setup(hass, {}) is True
    assert not hass.data.get(images_module._ROUTED_KEY)
