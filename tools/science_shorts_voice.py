"""Render English Zhan narration for a FlowKit video into its project TTS directory."""
from __future__ import annotations

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional

from tools.common.flow_client import FlowKitClient
from tools.common.settings import REPO_ROOT, ensure_utf8_console, env_float, env_str
from tools.common.tts import generate_speech
from tools.science_shorts_media import canonical_media_filename, resolve_project_dir, select_video_scenes

# Documentary English narration reads clearest slightly below 1.0x ad speed.
DEFAULT_SCIENCE_SHORTS_SPEED = 0.90
DEFAULT_LANGUAGE = "English"
DEFAULT_TTS_ENGINE = "omnivoice"


def resolve_narration_speed(speed: Optional[float] = None) -> float:
    """Resolve narration rate from CLI override, ``SCIENCE_SHORTS_OMNIVOICE_SPEED``, or default."""
    resolved = speed if speed is not None else env_float("SCIENCE_SHORTS_OMNIVOICE_SPEED", DEFAULT_SCIENCE_SHORTS_SPEED)
    if resolved <= 0:
        raise ValueError(f"Narration speed must be positive, got {resolved}")
    return resolved


def narrate(video_id: str, orders: set[int], *, speed: Optional[float] = None) -> None:
    profile = env_str("SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID")
    if not profile:
        raise ValueError("Set SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID in .env before narrating.")
    resolved_speed = resolve_narration_speed(speed)
    language = env_str("SCIENCE_SHORTS_LANGUAGE", DEFAULT_LANGUAGE)
    engine = env_str("SCIENCE_SHORTS_TTS_ENGINE", DEFAULT_TTS_ENGINE)

    client = FlowKitClient()
    video, selected, _ = select_video_scenes(client, video_id, orders)
    if any(not (s.get("narrator_text") or "").strip() for s in selected):
        raise ValueError("Every selected scene needs English narrator_text before synthesis.")

    directory = resolve_project_dir(client, video["project_id"], subdir="tts", repo_root=REPO_ROOT)
    with TemporaryDirectory(dir=directory) as staging:
        for scene in selected:
            order = scene["display_order"]
            filename = canonical_media_filename("scene", order, scene["id"], ".wav")
            wav = Path(staging) / filename
            print(f"Rendering scene {order} (speed={resolved_speed:.2f})...", flush=True)
            duration = generate_speech(
                scene["narrator_text"], wav, profile_id=profile, speed=resolved_speed,
                language=language, engine=engine, timeout=180,
            )
            destination = directory / filename
            wav.replace(destination)
            print(f"Scene {order}: {duration:.2f}s | {destination}", flush=True)


def main() -> None:
    ensure_utf8_console()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video_id")
    parser.add_argument("--scene", type=int, action="append", default=[],
                        help="Render this display order only. Repeat to select several scenes.")
    parser.add_argument("--speed", type=float, default=None,
                        help=f"Narration speed multiplier (default: {DEFAULT_SCIENCE_SHORTS_SPEED:.2f}).")
    args = parser.parse_args()
    narrate(args.video_id, set(args.scene), speed=args.speed)


if __name__ == "__main__":
    main()
