"""Assemble an English science Short with mobile-readable subtitles and documentary SFX."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any, Optional, Sequence
from urllib.parse import quote

from tools.common.ffmpeg import (
    DEFAULT_ENCODE,
    concat_list_line,
    filter_path,
    has_audio_stream,
    probe_dimensions,
    probe_duration,
    run_ffmpeg,
    try_probe_duration,
)
from tools.common.flow_client import FlowKitClient
from tools.common.media.flowmark import flow_watermark_filter_for
from tools.common.media.sfx import detect_sfx_events, synthesize_sfx_track
from tools.common.settings import REPO_ROOT, ensure_utf8_console
from tools.common.text import slugify
from tools.science_shorts_media import (
    _fetch_media_to_stage,
    _is_already_cleaned,
    _resolve_local_path,
    canonical_media_filename,
    resolve_project_dir,
    select_video_scenes,
)

DEFAULT_PAUSE_SECONDS = 0.75
DEFAULT_PRE_PAD_SECONDS = 0.15
DEFAULT_SUBTITLE_FONT_SIZE = 76
DEFAULT_LABEL_FONT_SIZE = 42
DEFAULT_CALLOUT_FONT_SIZE = 48
DEFAULT_MAX_CHARS_PER_LINE = 24
DEFAULT_LANDSCAPE_MAX_CHARS = 42
DEFAULT_FPS = 30
PORTRAIT_SIZE = (1080, 1920)
LANDSCAPE_SIZE = (1920, 1080)
TARGET_SIZE = PORTRAIT_SIZE


def target_size_for(orientation: str) -> tuple[int, int]:
    """Return output ``(width, height)`` for ``VERTICAL`` or ``HORIZONTAL``."""
    return LANDSCAPE_SIZE if orientation.upper() == "HORIZONTAL" else PORTRAIT_SIZE


def _sanitize_ass_text(text: str) -> str:
    """Strip newlines and ASS override braces/backslashes so arbitrary text renders literally."""
    cleaned = text.replace("{", "(").replace("}", ")").replace("\\", " ")
    return " ".join(cleaned.strip().split())


def _format_ass_time(seconds: float) -> str:
    total_cs = max(0, int(round(seconds * 100)))
    hrs, rem = divmod(total_cs, 360_000)
    mins, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f"{hrs}:{mins:02d}:{secs:02d}.{cs:02d}"


def _wrap_lines(text: str, max_chars: int = DEFAULT_MAX_CHARS_PER_LINE) -> list[str]:
    words = text.strip().split()
    if not words:
        return []
    lines: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for word in words:
        extra = len(word) + (1 if cur else 0)
        if cur and cur_len + extra > max_chars:
            lines.append(" ".join(cur))
            cur = [word]
            cur_len = len(word)
        else:
            cur.append(word)
            cur_len += extra
    if cur:
        lines.append(" ".join(cur))
    return lines


def chunk_caption_phrases(text: str, max_chars_per_line: int = DEFAULT_MAX_CHARS_PER_LINE) -> list[str]:
    """Split narration into punchy 1–2 line subtitle cards for mobile readability."""
    cleaned = _sanitize_ass_text(text)
    if not cleaned:
        return []
    sentences = [s.strip() for s in re.split(r"(?<=[.!?;:])\s+|(?<=,)\s+", cleaned) if s.strip()]
    cards: list[str] = []
    for sentence in sentences:
        lines = _wrap_lines(sentence, max_chars=max_chars_per_line)
        for i in range(0, len(lines), 2):
            cards.append(r"\N".join(lines[i : i + 2]))
    return cards


def build_scene_ass(
    narrator_text: str,
    *,
    speech_start: float,
    speech_duration: float,
    scene_duration: float,
    label_text: str = "",
    callouts: Sequence[dict[str, Any]] = (),
    font_size: int = DEFAULT_SUBTITLE_FONT_SIZE,
    label_font_size: int = DEFAULT_LABEL_FONT_SIZE,
    callout_font_size: int = DEFAULT_CALLOUT_FONT_SIZE,
    play_res: tuple[int, int] = PORTRAIT_SIZE,
) -> str:
    """Build an ASS subtitle script scaled cleanly to ``play_res`` with bold captions and labels."""
    play_w, play_h = play_res
    speech_margin_lr = max(48, int(round(72 * play_w / 1080)))
    speech_margin_v = max(60, int(round(310 * play_h / 1920)))
    label_margin_lr = max(48, int(round(68 * play_w / 1080)))
    label_margin_v = max(36, int(round(155 * play_h / 1920)))
    max_chars = DEFAULT_MAX_CHARS_PER_LINE if play_w <= play_h else DEFAULT_LANDSCAPE_MAX_CHARS

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {play_w}\n"
        f"PlayResY: {play_h}\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Speech,Arial,{font_size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,"
        f"-1,0,0,0,100,100,0,0,1,4.5,2,2,{speech_margin_lr},{speech_margin_lr},{speech_margin_v},1\n"
        f"Style: Label,Arial,{label_font_size},&H00FFFFFF,&H00FFFFFF,&HAA181818,&HAA181818,"
        f"-1,0,0,0,100,100,1.2,0,3,10,0,7,{label_margin_lr},{label_margin_lr},{label_margin_v},1\n"
        f"Style: Callout,Arial,{callout_font_size},&H00E8F2FF,&H00FFFFFF,&H00101010,&H99101010,"
        "-1,0,0,0,100,100,0.6,0,1,3.5,1.5,5,60,60,60,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events: list[str] = []
    safe_label = _sanitize_ass_text(label_text)
    if safe_label:
        label_end = max(0.4, scene_duration - 0.12)
        events.append(
            f"Dialogue: 0,{_format_ass_time(0.06)},{_format_ass_time(label_end)},"
            f"Label,,0,0,0,,{{\\fad(120,100)}}{safe_label}"
        )
    for item in callouts:
        text = _sanitize_ass_text(str(item.get("text") or ""))
        if not text:
            continue
        start = max(0.0, float(item.get("start", 0.3)))
        end = min(scene_duration - 0.1, float(item.get("end", max(start + 1.0, scene_duration - 0.3))))
        if end <= start:
            continue
        x = item.get("x")
        y = item.get("y")
        pos = f"\\pos({int(x)},{int(y)})" if x is not None and y is not None else ""
        events.append(
            f"Dialogue: 1,{_format_ass_time(start)},{_format_ass_time(end)},"
            f"Callout,,0,0,0,,{{{pos}\\fad(100,100)}}{text}"
        )

    cards = chunk_caption_phrases(narrator_text, max_chars_per_line=max_chars)
    if cards and speech_duration > 0:
        weights = [max(1, len(c.replace(r"\N", ""))) for c in cards]
        total_weight = sum(weights)
        speech_t0 = max(0.0, speech_start)
        cursor = speech_t0
        for idx, (card, weight) in enumerate(zip(cards, weights, strict=True)):
            seg_dur = speech_duration * (weight / total_weight)
            end = speech_t0 + speech_duration if idx == len(cards) - 1 else cursor + seg_dur
            events.append(
                f"Dialogue: 2,{_format_ass_time(cursor)},{_format_ass_time(end)},"
                f"Speech,,0,0,0,,{card}"
            )
            cursor = end

    return header + "\n".join(events) + ("\n" if events else "")


def _load_overlays(project_dir: Path, custom_path: Optional[Path]) -> dict[str, dict[str, Any]]:
    path = custom_path or (project_dir / "overlays.json")
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    return {}


def _resolve_scene_video(
    client: FlowKitClient,
    scene: dict[str, Any],
    prefix: str,
    project_dir: Path,
    stage_dir: Path,
) -> tuple[Path, bool]:
    """Resolve current DB video/4K URL first so regenerated remote clips beat stale local cache."""
    order = scene["display_order"]
    sid = scene["id"]
    upscale_dir = project_dir / "4k"
    clips_dir = project_dir / "clips"

    up_url = scene.get(f"{prefix}_upscale_url")
    up_mid = scene.get(f"{prefix}_upscale_media_id")
    if up_url or up_mid:
        local_up = _resolve_local_path(up_url)
        if local_up is not None:
            return local_up, _is_already_cleaned(up_url, upscale_dir, force=False)
        raw_up = stage_dir / f"src_4k_{order:03d}_{sid}.mp4"
        _fetch_media_to_stage(client, up_url, up_mid, raw_up, is_video=True)
        return raw_up, False

    vid_url = scene.get(f"{prefix}_video_url")
    vid_mid = scene.get(f"{prefix}_video_media_id")
    if vid_url or vid_mid:
        local_vid = _resolve_local_path(vid_url)
        if local_vid is not None:
            return local_vid, _is_already_cleaned(vid_url, clips_dir, force=False)
        raw_vid = stage_dir / f"src_{order:03d}_{sid}.mp4"
        _fetch_media_to_stage(client, vid_url, vid_mid, raw_vid, is_video=True)
        return raw_vid, False

    for fallback_dir in (upscale_dir, clips_dir):
        canonical = fallback_dir / canonical_media_filename("scene", order, sid, ".mp4", prefix)
        if canonical.is_file():
            return canonical, _is_already_cleaned(str(canonical), fallback_dir, force=False)

    raise ValueError(f"Scene {order} ({sid}) has no {prefix} video source")


def _render_scene_cut(
    client: FlowKitClient,
    scene: dict[str, Any],
    *,
    prefix: str,
    target_size: tuple[int, int],
    project_dir: Path,
    trimmed_dir: Path,
    stage_dir: Path,
    overlays: dict[str, dict[str, Any]],
    pause_s: float,
    pre_pad_s: float,
    font_size: int,
    sfx_volume: float,
    ambient_volume: float,
    narration_volume: float,
) -> Path:
    order = scene["display_order"]
    sid = scene["id"]
    wav = project_dir / "tts" / canonical_media_filename("scene", order, sid, ".wav")
    if not wav.is_file():
        raise FileNotFoundError(f"Missing Zhan TTS WAV for scene {order}: {wav}")

    src_video, already_clean = _resolve_scene_video(client, scene, prefix, project_dir, stage_dir)
    tts_dur = probe_duration(wav)
    vid_dur = try_probe_duration(src_video) or 0.0
    cut_dur = pre_pad_s + tts_dur + pause_s

    ov = overlays.get(str(order)) or overlays.get(sid) or {}
    label_text = str(ov.get("label") or "")
    callouts = ov.get("callouts") or ()

    ass_text = build_scene_ass(
        scene.get("narrator_text") or "",
        speech_start=pre_pad_s,
        speech_duration=tts_dur,
        scene_duration=cut_dur,
        label_text=label_text,
        callouts=callouts,
        font_size=font_size,
        play_res=target_size,
    )
    ass_file = trimmed_dir / f"scene_{order:03d}.ass"
    ass_file.write_text(ass_text, encoding="utf-8")

    cues = detect_sfx_events(
        scene.get("prompt") or "",
        video_prompt=scene.get("video_prompt") or "",
        scene_duration=cut_dur,
        include_cut_whoosh=True,
        has_label=bool(label_text.strip()),
    )
    sfx_wav = stage_dir / f"sfx_{order:03d}.wav"
    synthesize_sfx_track(cues, cut_dur, sfx_wav)

    v_filters: list[str] = ["setpts=PTS-STARTPTS"]
    if 0.0 < vid_dur < cut_dur:
        v_filters.append(f"tpad=stop_mode=clone:stop_duration={cut_dur - vid_dur + 0.1:.3f}")
    if not already_clean:
        v_filters.append(flow_watermark_filter_for(src_video))
    v_filters += [
        f"scale={target_size[0]}:{target_size[1]}:force_original_aspect_ratio=decrease",
        f"pad={target_size[0]}:{target_size[1]}:(ow-iw)/2:(oh-ih)/2",
        "setsar=1",
        f"fps={DEFAULT_FPS}",
        f"ass='{filter_path(ass_file)}'",
    ]
    video_graph = ",".join(v_filters)

    delay_ms = int(round(pre_pad_s * 1000))
    audio_chains = [
        f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,adelay={delay_ms}|{delay_ms},volume={narration_volume:.2f}[narr]",
        f"[2:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={sfx_volume:.2f}[sfx]",
    ]
    mix_inputs = ["[narr]", "[sfx]"]
    if has_audio_stream(src_video):
        audio_chains.append(f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={ambient_volume:.2f}[amb]")
        mix_inputs.append("[amb]")
    fade_dur = min(0.05, cut_dur * 0.1)
    fade_start = max(0.0, cut_dur - fade_dur)
    audio_chains.append(
        f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=longest:normalize=0,"
        f"afade=t=out:st={fade_start:.3f}:d={fade_dur:.3f},alimiter=limit=0.95[aout]"
    )
    filter_complex = f"[0:v]{video_graph}[vout];" + ";".join(audio_chains)

    clip_out = trimmed_dir / canonical_media_filename("cut", order, sid, ".mp4", prefix)
    clip_tmp = stage_dir / f"tmp_cut_{order:03d}.mp4"
    run_ffmpeg([
        "-i", str(src_video),
        "-i", str(wav),
        "-i", str(sfx_wav),
        "-filter_complex", filter_complex,
        "-map", "[vout]",
        "-map", "[aout]",
        "-t", f"{cut_dur:.3f}",
        *DEFAULT_ENCODE.video_args(),
        "-crf", "18",
        *DEFAULT_ENCODE.audio_args(),
        "-ac", "2",
        *DEFAULT_ENCODE.container_args(),
        "-movflags", "+faststart",
        str(clip_tmp),
    ])
    clip_tmp.replace(clip_out)
    print(f"Scene {order:03d}: tts={tts_dur:.2f}s cut={cut_dur:.2f}s sfx={len(cues)} -> {clip_out.name}", flush=True)
    return clip_out


def _concat_and_loudnorm(rendered_clips: Sequence[Path], stage_dir: Path, final_path: Path) -> None:
    concat_file = stage_dir / "concat.txt"
    concat_file.write_text("".join(concat_list_line(p) for p in rendered_clips), encoding="utf-8")
    joined_tmp = stage_dir / "joined.mp4"
    run_ffmpeg([
        "-f", "concat", "-safe", "0",
        "-i", str(concat_file),
        "-c", "copy",
        "-movflags", "+faststart",
        str(joined_tmp),
    ])
    final_tmp = stage_dir / "final.mp4"
    run_ffmpeg([
        "-i", str(joined_tmp),
        "-c:v", "copy",
        "-af", "loudnorm=I=-15:TP=-1.5:LRA=7",
        *DEFAULT_ENCODE.audio_args(),
        "-ac", "2",
        "-movflags", "+faststart",
        str(final_tmp),
    ])
    final_path.parent.mkdir(parents=True, exist_ok=True)
    final_tmp.replace(final_path)


def assemble_science_short(
    video_id: str,
    *,
    pause_s: float = DEFAULT_PAUSE_SECONDS,
    pre_pad_s: float = DEFAULT_PRE_PAD_SECONDS,
    font_size: int = DEFAULT_SUBTITLE_FONT_SIZE,
    sfx_volume: float = 0.65,
    ambient_volume: float = 0.55,
    narration_volume: float = 1.35,
    overlays_path: Optional[Path] = None,
    output_path: Optional[Path] = None,
    orientation: Optional[str] = None,
    client: Optional[FlowKitClient] = None,
) -> Path:
    """Trim, add documentary SFX, burn mobile-readable ASS captions, and normalize master MP4."""
    if pause_s < 0 or pre_pad_s < 0:
        raise ValueError(f"Timing pads must be non-negative, got pre_pad={pre_pad_s}, pause={pause_s}")
    if font_size <= 0:
        raise ValueError(f"Font size must be positive, got {font_size}")
    if min(sfx_volume, ambient_volume, narration_volume) < 0:
        raise ValueError("Audio volume multipliers must be non-negative")

    client = client or FlowKitClient()
    video, scenes, prefix = select_video_scenes(client, video_id, orientation_override=orientation)
    target_size = target_size_for(prefix)

    project_id = video["project_id"]
    project = client.request(f"/api/projects/{quote(project_id, safe='')}")
    project_dir = resolve_project_dir(client, project_id, repo_root=REPO_ROOT)
    trimmed_dir = resolve_project_dir(client, project_id, subdir="trimmed", repo_root=REPO_ROOT)
    overlays = _load_overlays(project_dir, overlays_path)

    target_name = f"{slugify(video.get('title') or project.get('name') or video_id) or 'science_short'}_final.mp4"
    final_path = Path(output_path) if output_path else (project_dir / target_name)

    with TemporaryDirectory(dir=trimmed_dir) as staging:
        stage_dir = Path(staging)
        rendered_clips = [
            _render_scene_cut(
                client,
                scene,
                prefix=prefix,
                target_size=target_size,
                project_dir=project_dir,
                trimmed_dir=trimmed_dir,
                stage_dir=stage_dir,
                overlays=overlays,
                pause_s=pause_s,
                pre_pad_s=pre_pad_s,
                font_size=font_size,
                sfx_volume=sfx_volume,
                ambient_volume=ambient_volume,
                narration_volume=narration_volume,
            )
            for scene in scenes
        ]
        _concat_and_loudnorm(rendered_clips, stage_dir, final_path)

    dims = probe_dimensions(final_path)
    dur = probe_duration(final_path)
    print(f"Master ready: {final_path} ({dims[0]}x{dims[1]}, {dur:.2f}s)", flush=True)
    return final_path


def main() -> None:
    ensure_utf8_console()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video_id")
    parser.add_argument("--pause", type=float, default=DEFAULT_PAUSE_SECONDS,
                        help=f"Pause after each spoken line in seconds (default: {DEFAULT_PAUSE_SECONDS}).")
    parser.add_argument("--pre-pad", type=float, default=DEFAULT_PRE_PAD_SECONDS,
                        help=f"Lead-in pause before speech on each cut (default: {DEFAULT_PRE_PAD_SECONDS}).")
    parser.add_argument("--font-size", type=int, default=DEFAULT_SUBTITLE_FONT_SIZE,
                        help=f"Speech ASS subtitle font size on 1080x1920 (default: {DEFAULT_SUBTITLE_FONT_SIZE}).")
    parser.add_argument("--sfx-volume", type=float, default=0.65)
    parser.add_argument("--ambient-volume", type=float, default=0.55)
    parser.add_argument("--narration-volume", type=float, default=1.35)
    parser.add_argument("--overlays", type=Path, default=None, help="Optional overlays JSON path.")
    parser.add_argument("--output", type=Path, default=None, help="Optional output MP4 path.")
    parser.add_argument("--orientation", choices=("VERTICAL", "HORIZONTAL"))
    args = parser.parse_args()
    assemble_science_short(
        args.video_id,
        pause_s=args.pause,
        pre_pad_s=args.pre_pad,
        font_size=args.font_size,
        sfx_volume=args.sfx_volume,
        ambient_volume=args.ambient_volume,
        narration_volume=args.narration_volume,
        overlays_path=args.overlays,
        output_path=args.output,
        orientation=args.orientation,
    )


if __name__ == "__main__":
    main()
