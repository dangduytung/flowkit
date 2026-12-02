"""Render Zhan narration (English, Vietnamese, or both) for a FlowKit video."""
from __future__ import annotations

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional

from tools.common.flow_client import FlowKitClient
from tools.common.science_shorts_lang import (
    OMNIVOICE_LANG_NAMES,
    load_localized_narration,
    normalize_lang_code,
    normalize_vietnamese_tts_text,
    resolve_cli_languages,
    resolve_scene_narration,
    tts_subdir_for,
)
from tools.common.settings import REPO_ROOT, ensure_utf8_console, env_float, env_str
from tools.common.tts import generate_speech
from tools.science_shorts_media import canonical_media_filename, resolve_project_dir, select_video_scenes

# Documentary narration reads clearest slightly below 1.0x ad speed.
DEFAULT_SCIENCE_SHORTS_SPEED = 0.90
DEFAULT_LANGUAGE = "English"
DEFAULT_TTS_ENGINE = "omnivoice"


def resolve_narration_speed(speed: Optional[float] = None) -> float:
    """Resolve narration rate from CLI override, ``SCIENCE_SHORTS_OMNIVOICE_SPEED``, or default."""
    resolved = speed if speed is not None else env_float("SCIENCE_SHORTS_OMNIVOICE_SPEED", DEFAULT_SCIENCE_SHORTS_SPEED)
    if resolved <= 0:
        raise ValueError(f"Narration speed must be positive, got {resolved}")
    return resolved


def resolve_profile_for(lang_code: Optional[str]) -> str:
    """Resolve the OmniVoice profile ID, checking optional per-language override first."""
    if lang_code:
        override = env_str(f"SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID_{lang_code.upper()}")
        if override:
            return override
    profile = env_str("SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID")
    if not profile:
        raise ValueError("Set SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID in .env before narrating.")
    return profile


def _omni_clip_step(cut_seconds: float) -> int:
    for step in (4, 6, 8, 10):
        if cut_seconds <= step:
            return step
    return 10


def narrate(
    video_id: str,
    orders: set[int],
    *,
    speed: Optional[float] = None,
    lang: Optional[str] = None,
    narration_path: Optional[Path] = None,
) -> dict[int, float]:
    """Synthesize Zhan narration WAVs for ``video_id`` in ``lang`` (or legacy default when ``None``)."""
    lang_code = normalize_lang_code(lang)
    profile = resolve_profile_for(lang_code)
    resolved_speed = resolve_narration_speed(speed)
    language = (
        OMNIVOICE_LANG_NAMES[lang_code]
        if lang_code
        else env_str("SCIENCE_SHORTS_LANGUAGE", DEFAULT_LANGUAGE)
    )
    engine = env_str("SCIENCE_SHORTS_TTS_ENGINE", DEFAULT_TTS_ENGINE)

    client = FlowKitClient()
    video, selected, _ = select_video_scenes(client, video_id, orders)
    project_dir = resolve_project_dir(client, video["project_id"], repo_root=REPO_ROOT)

    localized: dict[str, dict[str, str]] = {}
    if lang_code is not None or narration_path is not None:
        localized = load_localized_narration(project_dir, lang_code, custom_path=narration_path)
    elif any(not (s.get("narrator_text") or "").strip() for s in selected):
        raise ValueError("Every selected scene needs English narrator_text before synthesis.")

    lines: list[tuple[dict, str]] = []
    for scene in selected:
        order_key = str(scene["display_order"])
        sid = scene["id"]
        entry = localized.get(order_key) or localized.get(sid)
        caption, tts_text = resolve_scene_narration(scene, localized, lang_code)
        has_explicit_tts = bool(entry and entry.get("tts_text"))
        if lang_code == "vi" and not has_explicit_tts:
            tts_text = normalize_vietnamese_tts_text(tts_text)
        lines.append((scene, tts_text))

    directory = resolve_project_dir(client, video["project_id"], subdir=tts_subdir_for(lang_code), repo_root=REPO_ROOT)
    durations: dict[int, float] = {}
    with TemporaryDirectory(dir=directory) as staging:
        for scene, tts_text in lines:
            order = scene["display_order"]
            filename = canonical_media_filename("scene", order, scene["id"], ".wav")
            wav = Path(staging) / filename
            tag = f"[{lang_code}] " if lang_code else ""
            print(f"{tag}Rendering scene {order} (speed={resolved_speed:.2f}, lang={language})...", flush=True)
            duration = generate_speech(
                tts_text, wav, profile_id=profile, speed=resolved_speed,
                language=language, engine=engine, timeout=180,
            )
            destination = directory / filename
            wav.replace(destination)
            durations[order] = duration
            cut_est = duration + 0.90
            print(
                f"{tag}Scene {order}: tts={duration:.2f}s cut≈{cut_est:.2f}s "
                f"(omni>={_omni_clip_step(cut_est)}s) | {destination}",
                flush=True,
            )
    if durations:
        total_cut = sum(d + 0.90 for d in durations.values())
        tag = f"[{lang_code}] " if lang_code else ""
        print(f"{tag}Total estimated cut across {len(durations)} scene(s): {total_cut:.2f}s", flush=True)
    return durations


def main() -> None:
    ensure_utf8_console()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video_id")
    parser.add_argument("--scene", type=int, action="append", default=[],
                        help="Render this display order only. Repeat to select several scenes.")
    parser.add_argument("--speed", type=float, default=None,
                        help=f"Narration speed multiplier (default: {DEFAULT_SCIENCE_SHORTS_SPEED:.2f}).")
    parser.add_argument("--lang", action="append", default=[],
                        help="Target language(s): en, vi, both, or comma-separated (default: SCIENCE_SHORTS_LANGUAGES).")
    parser.add_argument("--narration", type=Path, default=None,
                        help="Optional narration JSON file overriding narration_<lang>.json.")
    args = parser.parse_args()

    client = FlowKitClient()
    video, _, _ = select_video_scenes(client, args.video_id, set(args.scene))
    project_dir = resolve_project_dir(client, video["project_id"], repo_root=REPO_ROOT)
    langs = resolve_cli_languages(args.lang, project_dir)
    if args.narration is not None and len(langs) != 1:
        raise ValueError("--narration can only be used with a single --lang target.")
    for lang_code in langs:
        narrate(args.video_id, set(args.scene), speed=args.speed, lang=lang_code, narration_path=args.narration)


if __name__ == "__main__":
    main()
