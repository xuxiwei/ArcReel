"""SaaS: storyboard frames are sent to Ark as asset-library references when the library can serve them."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from saas.adapter import frame_assets


def _media(role: str, locator: str, sha: str = "abc") -> SimpleNamespace:
    return SimpleNamespace(role=role, source_locator=locator, sha256=sha, staged_locator=f"staged/{locator}")


STAGED = [
    _media("start_image", "storyboards/scene_E1S01.png"),
    _media("end_image", "end_frames/scene_E1S01.png"),
    _media("reference", "characters/A.png"),
]


def _run(**kwargs):
    return asyncio.run(
        frame_assets.frame_asset_uris(
            backend=object(), project_name="p", project_path=Path("/nope"), staged_media=STAGED, **kwargs
        )
    )


def test_self_hosted_never_uses_the_library(monkeypatch):
    monkeypatch.setattr(frame_assets, "is_saas", lambda: False)
    assert _run() == {}


def test_frames_only_and_only_usable_ones(monkeypatch):
    monkeypatch.setattr(frame_assets, "is_saas", lambda: True)
    seen = []

    async def fake_uri(**kwargs):
        seen.append((kwargs["resource_type"], kwargs["resource_id"]))
        return "asset://start" if kwargs["resource_type"] == "storyboards" else None

    monkeypatch.setattr(frame_assets, "_frame_uri", fake_uri)
    assert _run() == {"start_image": "asset://start"}
    assert seen == [("storyboards", "E1S01"), ("end_frames", "E1S01")]


def test_a_failing_lookup_sends_the_image(monkeypatch):
    monkeypatch.setattr(frame_assets, "is_saas", lambda: True)

    async def boom(**_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(frame_assets, "_frame_uri", boom)
    assert _run() == {}


@pytest.fixture
def fake_db(monkeypatch):
    import lib.db as db

    async def get(*_args):
        return None

    @asynccontextmanager
    async def factory():
        yield SimpleNamespace(get=get)

    monkeypatch.setattr(db, "async_session_factory", factory)


def _frame_uri(**overrides):
    kwargs = {
        "backend": object(),
        "project_name": "p",
        "project_path": Path("/nope"),
        "resource_type": "storyboards",
        "resource_id": "E1S01",
        "sha256": "abc",
        "wait_seconds": 0,
    }
    kwargs.update(overrides)
    return asyncio.run(frame_assets._frame_uri(**kwargs))


def test_unbound_backend_sends_the_image(monkeypatch, fake_db):
    from lib.asset_library import generation_inputs

    async def no_scope(_session, _backend):
        return None

    monkeypatch.setattr(generation_inputs, "call_scope", no_scope)
    assert _frame_uri() is None


def test_unversioned_or_changed_frame_is_ingested_by_digest(monkeypatch, fake_db):
    """End frames have no version history: the staged bytes are ingested under a digest identity."""
    from lib.asset_library import generation_inputs
    from lib.asset_library import links as L

    async def scope(_session, _backend):
        return object()

    captured = {}

    async def selected(_session, **kwargs):
        captured["content_version_id"] = kwargs["content_version_id"]
        return SimpleNamespace(id=1)

    def no_version(*_a):
        raise L.UnprocessableError("provider_asset_upload_no_image")

    monkeypatch.setattr(generation_inputs, "call_scope", scope)
    monkeypatch.setattr(L, "_current_content_version", no_version)
    monkeypatch.setattr(L, "selected_link", selected)
    # the wait loop then reads the link: a gone link means "send the image"
    assert _frame_uri(locator="staged/end_frames/scene_E1S01.png") is None
    assert captured["content_version_id"] == "sha256-abc"


def test_unversioned_content_version_reads_the_staged_copy():
    cv = frame_assets._unversioned_content_version("end_frames", "E1S01", "f" * 64, "staged/x.png")
    assert cv.id == "sha256-" + "f" * 56
    assert cv.digest == "f" * 64
    assert cv.locator.path == "staged/x.png"
    assert len(cv.id) <= 64
