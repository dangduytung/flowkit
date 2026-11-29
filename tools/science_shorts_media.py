"""Download, remove Gemini/Flow watermarks, and re-register media for science Shorts."""
from __future__ import annotations

import argparse
import hashlib
import shutil
import urllib.error
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Iterable, Optional
from urllib.parse import quote, urlsplit
from urllib.request import url2pathname

from tools.common.constants import IMAGE_SUFFIXES, VIDEO_SUFFIXES
from tools.common.flow_client import FlowKitClient, download
from tools.common.media.flowmark import remove_image_watermark, remove_video_watermark
from tools.common.settings import REPO_ROOT, ensure_utf8_console


def _resolve_local_path(url: Optional[str]) -> Optional[Path]:
    """Resolve ``file://`` URIs or plain filesystem paths to an existing Path."""
    if not url:
        return None
    parsed = urlsplit(url)
    if parsed.scheme == "file":
        raw = f"//{parsed.netloc}{parsed.path}" if parsed.netloc else parsed.path
        candidate = Path(url2pathname(raw))
        return candidate if candidate.is_file() else None
    if parsed.scheme in ("http", "https"):
        return None
    candidate = Path(url)
    if candidate.is_file():
        return candidate
    rel = REPO_ROOT / url
    return rel if rel.is_file() else None


def _is_inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def resolve_project_dir(
    client: FlowKitClient,
    project_id: str,
    *,
    subdir: Optional[str] = None,
    repo_root: Optional[Path] = None,
) -> Path:
    """Resolve ``output/<slug>[/<subdir>]`` validated against ``repo_root / 'output'``."""
    root = repo_root if repo_root is not None else REPO_ROOT
    output_root = (root / "output").resolve()
    pid = quote(project_id, safe="")
    project_output = client.request(f"/api/projects/{pid}/output-dir")
    target = (root / project_output["path"]).resolve()
    target.relative_to(output_root)
    if subdir:
        target = (target / subdir).resolve()
        target.relative_to(output_root)
    target.mkdir(parents=True, exist_ok=True)
    return target


def _safe_filename(name: str) -> str:
    if Path(name).name != name:
        raise ValueError(f"Invalid media filename: {name!r}")
    return name


def canonical_media_filename(kind: str, order: int, sid: str, suffix: str, prefix: str = "vertical") -> str:
    """Build deterministic project-local filenames separated cleanly by orientation when non-vertical."""
    tag = "" if prefix == "vertical" else f"_{prefix}"
    return _safe_filename(f"{kind}{tag}_{order:03d}_{sid}{suffix}")


def _infer_suffix(url: Optional[str], allowed: tuple[str, ...], default: str) -> str:
    if url:
        suffix = Path(urlsplit(url).path).suffix.lower()
        if suffix in allowed:
            return suffix
    return default


def _extract_fresh_media_url(payload: Any, is_video: bool) -> Optional[str]:
    """Extract a signed URL from ``GET /api/flow/media/{media_id}`` response."""
    if not isinstance(payload, dict):
        return None
    if is_video:
        video = payload.get("video")
        if isinstance(video, dict):
            return video.get("fifeUrl") or video.get("videoUri") or video.get("url")
        return payload.get("fifeUrl") or payload.get("videoUri")
    media = payload.get("media")
    if isinstance(media, list) and media:
        gen = (media[0].get("image") or {}).get("generatedImage") or {}
        if gen.get("fifeUrl") or gen.get("imageUri"):
            return gen.get("fifeUrl") or gen.get("imageUri")
    image = payload.get("image")
    if isinstance(image, dict):
        gen = image.get("generatedImage") or {}
        if gen.get("fifeUrl") or gen.get("imageUri"):
            return gen.get("fifeUrl") or gen.get("imageUri")
    return payload.get("fifeUrl") or payload.get("imageUri")


def _fetch_media_to_stage(
    client: FlowKitClient,
    url: Optional[str],
    media_id: Optional[str],
    dest: Path,
    *,
    is_video: bool,
) -> Path:
    """Copy a local file or download a remote URL, refreshing via media_id on HTTP error."""
    local = _resolve_local_path(url)
    if local is not None:
        shutil.copy2(local, dest)
        return dest

    last_exc: Optional[Exception] = None
    if url:
        try:
            return download(url, dest)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last_exc = exc

    if media_id:
        refreshed = client.request(f"/api/flow/media/{quote(media_id, safe='')}")
        fresh_url = _extract_fresh_media_url(refreshed, is_video=is_video)
        if fresh_url:
            return download(fresh_url, dest)

    if last_exc is not None:
        raise last_exc
    raise ValueError("No downloadable media URL or media_id available")


def _file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _marker_path(target: Path) -> Path:
    return target.with_name(f".{target.name}.cleaned")


def _is_already_cleaned(url: Optional[str], expected_dir: Path, force: bool) -> bool:
    if force:
        return False
    local = _resolve_local_path(url)
    if local is not None and _is_inside(local, expected_dir):
        marker = _marker_path(local)
        return marker.is_file() and marker.read_text(encoding="utf-8").strip() == _file_digest(local)
    return False


def _mark_cleaned(target: Path) -> None:
    _marker_path(target).write_text(_file_digest(target), encoding="utf-8")


def _stage_and_clean(
    client: FlowKitClient,
    *,
    url: Optional[str],
    media_id: Optional[str],
    dest: Path,
    expected_dir: Path,
    stage_path: Path,
    is_video: bool,
    force: bool,
    cleaner: Callable[[Path, Path], Path],
) -> bool:
    """Download/copy source to ``stage_path``, run ``cleaner`` -> ``dest``, and stamp SHA marker.

    Returns ``False`` when ``url`` already points to an intact cleaned artifact under ``expected_dir``.
    """
    if _is_already_cleaned(url, expected_dir, force):
        return False
    _fetch_media_to_stage(client, url, media_id, stage_path, is_video=is_video)
    cleaner(stage_path, dest)
    _mark_cleaned(dest)
    return True


def select_video_scenes(
    client: FlowKitClient,
    video_id: str,
    orders: Iterable[int] = (),
    orientation_override: Optional[str] = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
    """Fetch video metadata plus ordered/validated scene rows and orientation prefix."""
    wanted = set(orders)
    vid = quote(video_id, safe="")
    video = client.request(f"/api/videos/{vid}")
    scenes = client.request(f"/api/scenes?video_id={vid}")
    missing = wanted.difference(scene["display_order"] for scene in scenes)
    if missing:
        raise ValueError(f"Unknown scene orders: {sorted(missing)}")
    selected = sorted(
        (s for s in scenes if not wanted or s["display_order"] in wanted),
        key=lambda s: s["display_order"],
    )
    if not selected:
        raise ValueError(f"No scenes found for video {video_id}")
    orientation = (orientation_override or video.get("orientation") or "VERTICAL").upper()
    if orientation not in ("VERTICAL", "HORIZONTAL"):
        raise ValueError(f"Invalid orientation: {orientation!r}")
    return video, selected, orientation.lower()


def clean_refs(
    project_id: str,
    *,
    force: bool = False,
    client: Optional[FlowKitClient] = None,
    cleaner: Callable[[Path, Path], Path] = remove_image_watermark,
) -> list[dict[str, str]]:
    """Download, de-watermark, re-upload, and patch project reference images."""
    client = client or FlowKitClient()
    pid = quote(project_id, safe="")
    entities = client.request(f"/api/projects/{pid}/characters")
    if not entities:
        raise ValueError(f"No linked entities found for project {project_id}")
    refs_dir = resolve_project_dir(client, project_id, subdir="refs")

    cleaned: list[dict[str, str]] = []
    with TemporaryDirectory(dir=refs_dir) as staging:
        stage_dir = Path(staging)
        for index, entity in enumerate(entities):
            cid = entity["id"]
            label = entity.get("name", cid)
            url = entity.get("reference_image_url")
            media_id = entity.get("media_id")
            if not url and not media_id:
                raise ValueError(f"Entity {label} has no generated reference image")

            suffix = _infer_suffix(url, IMAGE_SUFFIXES, ".jpg")
            filename = canonical_media_filename("ref", index, cid, suffix)
            dest = refs_dir / filename
            print(f"Checking ref {index:03d} ({label})...", flush=True)
            did_clean = _stage_and_clean(
                client,
                url=url,
                media_id=media_id,
                dest=dest,
                expected_dir=refs_dir,
                stage_path=stage_dir / f"raw_{filename}",
                is_video=False,
                force=force,
                cleaner=cleaner,
            )
            if not did_clean:
                print(f"Skipping ref {index:03d} ({label}) — already cleaned", flush=True)
                continue

            new_media_id = client.upload_image(dest, project_id=project_id)
            client.patch(
                f"/api/characters/{quote(cid, safe='')}",
                {"media_id": new_media_id, "reference_image_url": dest.resolve().as_uri()},
            )
            cleaned.append({"character_id": cid, "media_id": new_media_id, "path": str(dest)})
            print(f"Ref {index:03d} clean: media_id={new_media_id} | {dest}", flush=True)
    return cleaned


def clean_stills(
    video_id: str,
    orders: set[int] = frozenset(),
    *,
    orientation: Optional[str] = None,
    force: bool = False,
    client: Optional[FlowKitClient] = None,
    cleaner: Callable[[Path, Path], Path] = remove_image_watermark,
) -> list[dict[str, str]]:
    """Download, de-watermark, re-upload, and patch scene stills before video generation."""
    client = client or FlowKitClient()
    video, selected, prefix = select_video_scenes(client, video_id, orders, orientation)
    project_id = video["project_id"]
    scenes_dir = resolve_project_dir(client, project_id, subdir="scenes")

    cleaned: list[dict[str, str]] = []
    with TemporaryDirectory(dir=scenes_dir) as staging:
        stage_dir = Path(staging)
        for scene in selected:
            sid = scene["id"]
            order = scene["display_order"]
            url_key = f"{prefix}_image_url"
            mid_key = f"{prefix}_image_media_id"
            url = scene.get(url_key)
            media_id = scene.get(mid_key)
            if not url and not media_id:
                raise ValueError(f"Scene {order} ({sid}) has no {prefix} still image")

            suffix = _infer_suffix(url, IMAGE_SUFFIXES, ".jpg")
            filename = canonical_media_filename("still", order, sid, suffix, prefix)
            dest = scenes_dir / filename
            did_clean = _stage_and_clean(
                client,
                url=url,
                media_id=media_id,
                dest=dest,
                expected_dir=scenes_dir,
                stage_path=stage_dir / f"raw_{filename}",
                is_video=False,
                force=force,
                cleaner=cleaner,
            )
            if not did_clean:
                print(f"Skipping still {order:03d} ({sid}) — already cleaned", flush=True)
                continue

            new_media_id = client.upload_image(dest, project_id=project_id)
            client.patch(
                f"/api/scenes/{quote(sid, safe='')}",
                {mid_key: new_media_id, url_key: dest.resolve().as_uri()},
            )
            cleaned.append({"scene_id": sid, "media_id": new_media_id, "path": str(dest)})
            print(f"Still {order:03d} clean: media_id={new_media_id} | {dest}", flush=True)
    return cleaned


def clean_videos(
    video_id: str,
    orders: set[int] = frozenset(),
    *,
    orientation: Optional[str] = None,
    force: bool = False,
    client: Optional[FlowKitClient] = None,
    cleaner: Callable[[Path, Path], Path] = remove_video_watermark,
) -> list[dict[str, str]]:
    """Download and de-watermark generated scene clips (and 4K upscales when present)."""
    client = client or FlowKitClient()
    video, selected, prefix = select_video_scenes(client, video_id, orders, orientation)
    project_id = video["project_id"]
    clips_dir = resolve_project_dir(client, project_id, subdir="clips")
    upscale_dir = resolve_project_dir(client, project_id, subdir="4k")

    cleaned: list[dict[str, str]] = []
    with TemporaryDirectory(dir=clips_dir) as staging:
        stage_dir = Path(staging)
        for scene in selected:
            sid = scene["id"]
            order = scene["display_order"]
            patch_updates: dict[str, str] = {}

            vid_url_key = f"{prefix}_video_url"
            vid_mid_key = f"{prefix}_video_media_id"
            vid_url = scene.get(vid_url_key)
            vid_mid = scene.get(vid_mid_key)
            if not vid_url and not vid_mid:
                raise ValueError(f"Scene {order} ({sid}) has no {prefix} video")

            vid_name = canonical_media_filename("scene", order, sid, _infer_suffix(vid_url, VIDEO_SUFFIXES, ".mp4"), prefix)
            vid_dest = clips_dir / vid_name
            if _stage_and_clean(
                client,
                url=vid_url,
                media_id=vid_mid,
                dest=vid_dest,
                expected_dir=clips_dir,
                stage_path=stage_dir / f"raw_{vid_name}",
                is_video=True,
                force=force,
                cleaner=cleaner,
            ):
                patch_updates[vid_url_key] = vid_dest.resolve().as_uri()
                cleaned.append({"scene_id": sid, "kind": "video", "path": str(vid_dest)})
                print(f"Video {order:03d} clean | {vid_dest}", flush=True)
            else:
                print(f"Skipping video {order:03d} ({sid}) — already cleaned", flush=True)

            up_url_key = f"{prefix}_upscale_url"
            up_mid_key = f"{prefix}_upscale_media_id"
            up_url = scene.get(up_url_key)
            up_mid = scene.get(up_mid_key)
            canonical_4k = upscale_dir / canonical_media_filename("scene", order, sid, ".mp4", prefix)
            if up_url or up_mid:
                if _stage_and_clean(
                    client,
                    url=up_url,
                    media_id=up_mid,
                    dest=canonical_4k,
                    expected_dir=upscale_dir,
                    stage_path=stage_dir / f"raw_4k_{canonical_4k.name}",
                    is_video=True,
                    force=force,
                    cleaner=cleaner,
                ):
                    patch_updates[up_url_key] = canonical_4k.resolve().as_uri()
                    cleaned.append({"scene_id": sid, "kind": "upscale", "path": str(canonical_4k)})
                    print(f"4K video {order:03d} clean | {canonical_4k}", flush=True)
                else:
                    print(f"Skipping 4K video {order:03d} ({sid}) — already cleaned", flush=True)

            if patch_updates:
                client.patch(f"/api/scenes/{quote(sid, safe='')}", patch_updates)
    return cleaned


def main() -> None:
    ensure_utf8_console()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_refs = sub.add_parser("clean-refs", help="Clean Gemini logo from entity reference images and update media_ids.")
    p_refs.add_argument("project_id")
    p_refs.add_argument("--force", action="store_true")

    for name, help_text in (
        ("clean-stills", "Clean Gemini logo from scene stills and re-upload clean media_ids before video gen."),
        ("clean-videos", "Clean Flow/Gemini logo from generated scene videos and point scenes at local clips."),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("video_id")
        p.add_argument("--scene", type=int, action="append", default=[],
                       help="Process this display order only. Repeat to select several scenes.")
        p.add_argument("--orientation", choices=("VERTICAL", "HORIZONTAL"))
        p.add_argument("--force", action="store_true")

    args = parser.parse_args()
    if args.command == "clean-refs":
        clean_refs(args.project_id, force=args.force)
    elif args.command == "clean-stills":
        clean_stills(args.video_id, set(args.scene), orientation=args.orientation, force=args.force)
    elif args.command == "clean-videos":
        clean_videos(args.video_id, set(args.scene), orientation=args.orientation, force=args.force)


if __name__ == "__main__":
    main()
