"""SaaS: storyboard frames go to Ark as private-asset-library references.

Seedance rejects a first frame that shows a realistic face (``InputImageSensitiveContentDetected.
PrivacyInformation``) unless the image comes from the account's private asset library. In storyboard mode
the first frame is the shot's storyboard image, which upstream never sends as an asset. Before a storyboard
video is submitted to a backend with a bound library, this module ingests the frame images (reusing the
upstream link machinery and ingest loop), waits until the provider has them, and hands back
``asset://`` references for the ``first_frame`` / ``last_frame`` slots.

Anything short of an active asset — library off or unbound, ingest failed, digest mismatch, timeout —
returns no reference for that frame, and the image itself is sent exactly as before.

Self-hosted mode: never runs (returns no references).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from saas.adapter.mode import is_saas

if TYPE_CHECKING:
    from lib.script.reference_video.execution_checkpoint import StagedProviderMedia

logger = logging.getLogger(__name__)

FRAME_ROLES = ("start_image", "end_image")
WAIT_SECONDS = 240.0
POLL_SECONDS = 3.0


async def _frame_uri(
    *,
    backend: object,
    project_name: str,
    project_path: Path,
    resource_type: str,
    resource_id: str,
    sha256: str,
    wait_seconds: float,
) -> str | None:
    from lib.asset_library import links as L
    from lib.asset_library.generation_inputs import call_scope
    from lib.asset_library.ingest import wake_asset_ingest
    from lib.db import async_session_factory
    from lib.db.models.asset_library import AssetLibraryAccount, ProviderAssetLink

    async with async_session_factory() as session:
        scope = await call_scope(session, backend)
        if scope is None:
            return None
        try:
            content_version = await asyncio.to_thread(
                L._current_content_version, project_path, resource_type, resource_id
            )
        except Exception:
            return None
        if content_version.id is None or (content_version.digest or "") != sha256:
            return None  # the image being sent is not the frame's current version
        link = await L.selected_link(
            session, project_name=project_name, content_version_id=content_version.id, scope=scope
        )
        if link is None:
            if await session.get(AssetLibraryAccount, scope.account_id) is None:
                return None
            link = await L.request_upload(
                session,
                project_name=project_name,
                target=L.UploadTarget(content_version=content_version),
                account_id=scope.account_id,
            )
            await session.commit()
            wake_asset_ingest()
            logger.info("storyboard frame %s/%s submitted to the asset library", resource_type, resource_id)
        link_id = link.id

    deadline = time.monotonic() + wait_seconds
    while True:
        async with async_session_factory() as session:
            link = await session.get(ProviderAssetLink, link_id)
            if link is None or not link.selected:
                return None
            if L.is_usable(link):
                return L.asset_uri(link)
            if link.state == "failed":
                logger.info(
                    "storyboard frame %s/%s ingest failed (%s); sending the image",
                    resource_type,
                    resource_id,
                    link.error_code,
                )
                return None
        if time.monotonic() >= deadline:
            logger.warning(
                "storyboard frame %s/%s not in the library after %ss", resource_type, resource_id, wait_seconds
            )
            return None
        await asyncio.sleep(POLL_SECONDS)


async def frame_asset_uris(
    *,
    backend: object,
    project_name: str,
    project_path: Path,
    staged_media: Iterable[StagedProviderMedia],
    wait_seconds: float = WAIT_SECONDS,
) -> dict[str, str]:
    """``{"start_image": "asset://…", "end_image": …}`` for the frames that are usable as assets."""
    if not is_saas() or backend is None:
        return {}
    from lib.project.resource_paths import resource_of_path

    uris: dict[str, str] = {}
    for media in staged_media:
        if media.role not in FRAME_ROLES:
            continue
        resource = resource_of_path(media.source_locator)
        if resource is None:
            continue
        try:
            uri = await _frame_uri(
                backend=backend,
                project_name=project_name,
                project_path=project_path,
                resource_type=resource[0],
                resource_id=resource[1],
                sha256=media.sha256,
                wait_seconds=wait_seconds,
            )
        except Exception:
            logger.exception("storyboard frame asset lookup failed; sending the image")
            uri = None
        if uri:
            uris[media.role] = uri
    return uris
