"""SaaS: storyboard frames are sent to Ark as asset-library references when the library can serve them."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from saas.adapter import frame_assets


def _media(role: str, locator: str, sha: str = "abc") -> SimpleNamespace:
    return SimpleNamespace(role=role, source_locator=locator, sha256=sha)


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

    @asynccontextmanager
    async def factory():
        yield SimpleNamespace(get=None)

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


def test_frame_changed_since_staging_sends_the_image(monkeypatch, fake_db):
    from lib.asset_library import generation_inputs
    from lib.asset_library import links as L

    async def scope(_session, _backend):
        return object()

    monkeypatch.setattr(generation_inputs, "call_scope", scope)
    monkeypatch.setattr(L, "_current_content_version", lambda *_a: SimpleNamespace(id="cv", digest="other"))
    assert _frame_uri() is None
