"""Assemble a science Short (English, Vietnamese, or both) with mobile subtitles and SFX."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any, Mapping, Optional, Sequence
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
from tools.common.media.sfx import (
    detect_sfx_events,
    resolve_science_bgm,
    synthesize_science_bed,
    synthesize_sfx_track,
)
from tools.common.science_shorts_lang import (
    load_localized_narration,
    normalize_lang_code,
    resolve_cli_languages,
    resolve_final_mp4_path,
    resolve_overlays_path,
    resolve_scene_narration,
    trimmed_subdir_for,
    tts_subdir_for,
)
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
DEFAULT_PORTRAIT_SPEECH_MARGIN_V = 400
DEFAULT_LANDSCAPE_SPEECH_MARGIN_V = 110
DEFAULT_PORTRAIT_SPEECH_MARGIN_LR = 84
DEFAULT_FPS = 30
DEFAULT_BGM_VOLUME = 0.18
PORTRAIT_SIZE = (1080, 1920)
LANDSCAPE_SIZE = (1920, 1080)
TARGET_SIZE = PORTRAIT_SIZE

HIGHLIGHT_COLOR_ASS = "&H0045E0FF&"
BASE_SPEECH_COLOR_ASS = "&H00FFFFFF&"
HIGHLIGHT_OPEN = r"{\c&H0045E0FF&}"
HIGHLIGHT_CLOSE = r"{\c&H00FFFFFF&}"
_AUTO_HIGHLIGHT_RE = re.compile(
    r"(?:(?<![\w.])\d+(?:[.,]\d+)?(?:\s*(?:°|%|×|mm|cm|km|ms|th|st|nd|rd|x)\b|[°%×])?|\b(?:X-rays?|X-quang|CT|MRI|3D)\b)"
)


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


_CLAUSE_SPLIT_RE = re.compile(r"(?<=[.!?;:])\s+|(?<=,)\s+|(?<=—)\s*")
_DANGLING_TAIL_WORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "for", "nor", "so", "yet",
    "of", "in", "on", "at", "to", "by", "as", "from", "with", "without",
    "into", "onto", "upon", "over", "under", "through", "between", "around",
    "about", "than", "that", "this", "these", "those", "its", "their", "my",
    "your", "his", "her", "our", "is", "are", "was", "were", "be", "called",
    "và", "hoặc", "nhưng", "mà", "nên", "thì", "là", "của", "cho", "với",
    "về", "vào", "ra", "lên", "xuống", "qua", "lại", "tại", "từ", "đến",
    "bị", "được", "để", "như", "khi", "nếu", "vì", "do", "bằng", "trên",
    "dưới", "trong", "ngoài", "sau", "trước", "giữa", "cùng", "theo", "thay",
    "bên", "phía", "ở", "làm", "gây", "lỗ", "ánh", "động", "cản",
})


def _balance_two_lines(words: Sequence[str], max_chars: int) -> list[str]:
    """Wrap words into lines and pull dangling tail words down into line 2 when it fits."""
    lines = _wrap_lines(" ".join(words), max_chars=max_chars)
    if len(lines) != 2:
        return lines
    l0 = lines[0].split()
    l1 = lines[1].split()
    while len(l0) >= 2 and l0[-1].strip(",.!?;:—()\"'").lower() in _DANGLING_TAIL_WORDS:
        candidate = " ".join([l0[-1], *l1])
        if len(candidate) <= max_chars:
            l1.insert(0, l0.pop())
        else:
            break
    return [" ".join(l0), " ".join(l1)]


def _card_boundary_penalty(left_word: str, right_word: str) -> float:
    """Discourage breaking cards after articles/prepositions, numbers, or inside proper nouns."""
    l_clean = left_word.strip(",.!?;:—()\"'")
    r_clean = right_word.strip(",.!?;:—()\"'")
    penalty = 0.0
    if l_clean.lower() in _DANGLING_TAIL_WORDS:
        penalty += 500.0
    if any(ch.isdigit() for ch in l_clean) and not l_clean.endswith(("°", "%", "×")):
        penalty += 600.0
    if l_clean and r_clean and l_clean[0].isupper() and r_clean[0].isupper():
        penalty += 600.0
    return penalty


def _partition_clause_cards(words: Sequence[str], num_cards: int, max_chars: int) -> list[list[str]]:
    """Split a clause into ``num_cards`` balanced 1–2 line cards without orphan 1-word cards."""
    n = len(words)
    if num_cards <= 1 or n <= 1:
        return [_balance_two_lines(words, max_chars)]
    target_len = sum(len(w) for w in words) + max(0, n - 1)
    avg_len = target_len / num_cards

    for min_words in (2, 1):
        if n < num_cards * min_words:
            continue
        memo: dict[tuple[int, int], Optional[tuple[float, list[list[str]]]]] = {}

        def _solve(idx: int, rem: int) -> Optional[tuple[float, list[list[str]]]]:
            key = (idx, rem)
            if key in memo:
                return memo[key]
            if rem == 1:
                seg = words[idx:]
                if len(seg) < min_words:
                    memo[key] = None
                    return None
                lines = _wrap_lines(" ".join(seg), max_chars=max_chars)
                if len(lines) > 2:
                    memo[key] = None
                    return None
                lines = _balance_two_lines(seg, max_chars)
                seg_len = sum(len(w) for w in seg) + max(0, len(seg) - 1)
                memo[key] = ((seg_len - avg_len) ** 2, [lines])
                return memo[key]

            best: Optional[tuple[float, list[list[str]]]] = None
            max_end = n - (rem - 1) * min_words
            for end in range(idx + min_words, max_end + 1):
                seg = words[idx:end]
                if len(_wrap_lines(" ".join(seg), max_chars=max_chars)) > 2:
                    break
                rest = _solve(end, rem - 1)
                if rest is None:
                    continue
                lines = _balance_two_lines(seg, max_chars)
                seg_len = sum(len(w) for w in seg) + max(0, len(seg) - 1)
                penalty = _card_boundary_penalty(seg[-1], words[end])
                if len(lines) == 1 and len(seg) == 1:
                    penalty += 500.0
                cost = (seg_len - avg_len) ** 2 + penalty + rest[0]
                if best is None or cost < best[0]:
                    best = (cost, [lines, *rest[1]])
            memo[key] = best
            return best

        solved = _solve(0, num_cards)
        if solved is not None:
            return solved[1]

    greedy = _wrap_lines(" ".join(words), max_chars=max_chars)
    return [greedy[i : i + 2] for i in range(0, len(greedy), 2)]


def chunk_caption_phrases(text: str, max_chars_per_line: int = DEFAULT_MAX_CHARS_PER_LINE) -> list[str]:
    """Split narration into balanced 1–2 line subtitle cards without single-word orphans."""
    cleaned = _sanitize_ass_text(text)
    if not cleaned:
        return []
    clauses = [s.strip() for s in _CLAUSE_SPLIT_RE.split(cleaned) if s.strip()]
    cards: list[str] = []
    for clause in clauses:
        words = clause.split()
        greedy = _wrap_lines(clause, max_chars=max_chars_per_line)
        num_cards = max(1, math.ceil(len(greedy) / 2))
        for card_lines in _partition_clause_cards(words, num_cards, max_chars_per_line):
            cards.append(r"\N".join(card_lines))
    return cards


def _apply_keyword_highlights(card: str, highlights: Sequence[str] = ()) -> str:
    """Accent numeric metrics, modalities, and scene keywords in warm gold for mobile scannability."""
    branches: list[str] = []
    cleaned_phrases = sorted(
        {p for raw in highlights if (p := _sanitize_ass_text(str(raw)))},
        key=len,
        reverse=True,
    )
    for phrase in cleaned_phrases:
        parts = [re.escape(tok) for tok in phrase.split()]
        body = r"(?:\s+|\\N)".join(parts)
        prefix = r"(?<!\w)" if phrase[0].isalnum() else ""
        suffix = r"(?!\w)" if phrase[-1].isalnum() else ""
        branches.append(f"{prefix}{body}{suffix}")
    branches.append(_AUTO_HIGHLIGHT_RE.pattern)
    pattern = re.compile("|".join(branches), flags=re.IGNORECASE)

    def _wrap(match: re.Match[str]) -> str:
        return f"{HIGHLIGHT_OPEN}{match.group(0)}{HIGHLIGHT_CLOSE}"

    return pattern.sub(_wrap, card)


def build_scene_ass(
    narrator_text: str,
    *,
    speech_start: float,
    speech_duration: float,
    scene_duration: float,
    label_text: str = "",
    callouts: Sequence[dict[str, Any]] = (),
    highlights: Sequence[str] = (),
    progress_start: Optional[float] = None,
    progress_end: Optional[float] = None,
    font_size: int = DEFAULT_SUBTITLE_FONT_SIZE,
    label_font_size: int = DEFAULT_LABEL_FONT_SIZE,
    callout_font_size: int = DEFAULT_CALLOUT_FONT_SIZE,
    play_res: tuple[int, int] = PORTRAIT_SIZE,
) -> str:
    """Build an ASS subtitle script scaled cleanly to ``play_res`` with highlights, pill callouts, and labels."""
    play_w, play_h = play_res
    is_portrait = play_h >= play_w
    speech_margin_lr = max(48, int(round(DEFAULT_PORTRAIT_SPEECH_MARGIN_LR * play_w / 1080)))
    base_margin_v = DEFAULT_PORTRAIT_SPEECH_MARGIN_V if is_portrait else DEFAULT_LANDSCAPE_SPEECH_MARGIN_V
    base_h = 1920 if is_portrait else 1080
    speech_margin_v = max(60, int(round(base_margin_v * play_h / base_h)))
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
        f"Style: Callout,Arial,{callout_font_size},&H00F4F8FF,&H00FFFFFF,&HAA0C1118,&HAA0C1118,"
        "-1,0,0,0,100,100,0.6,0,3,11,0,5,60,60,60,1\n"
        "Style: BarBg,Arial,48,&H44080C12,&H44080C12,&H00000000,&H00000000,"
        "0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n"
        "Style: BarFill,Arial,48,&H1A45E0FF,&H1A45E0FF,&H00000000,&H00000000,"
        "0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events: list[str] = []
    if progress_start is not None and progress_end is not None and scene_duration > 0:
        p0 = max(0.0, min(100.0, float(progress_start) * 100.0))
        p1 = max(p0, min(100.0, float(progress_end) * 100.0))
        bar_h = max(4, int(round(4 * play_h / 1920)))
        bar_rect = f"m 0 0 l {play_w} 0 l {play_w} {bar_h} l 0 {bar_h}"
        dur_ms = max(50, int(round(scene_duration * 1000)))
        t0, t1 = _format_ass_time(0.0), _format_ass_time(scene_duration)
        events.append(f"Dialogue: 0,{t0},{t1},BarBg,,0,0,0,,{{\\an7\\pos(0,0)\\p1}}{bar_rect}")
        events.append(
            f"Dialogue: 1,{t0},{t1},BarFill,,0,0,0,,{{\\an7\\pos(0,0)\\fscx{p0:.2f}\\fscy100"
            f"\\t(0,{dur_ms},\\fscx{p1:.2f})\\p1}}{bar_rect}"
        )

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
            styled_card = _apply_keyword_highlights(card, highlights=highlights)
            events.append(
                f"Dialogue: 2,{_format_ass_time(cursor)},{_format_ass_time(end)},"
                f"Speech,,0,0,0,,{styled_card}"
            )
            cursor = end

    return header + "\n".join(events) + ("\n" if events else "")


def _load_overlays(
    project_dir: Path,
    custom_path: Optional[Path],
    lang: Optional[str] = None,
) -> dict[str, dict[str, Any]]:
    path = resolve_overlays_path(project_dir, lang, custom_path)
    if path is None or not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    return {}


def _resolve_tts_wav(project_dir: Path, order: int, sid: str, lang: Optional[str]) -> Path:
    filename = canonical_media_filename("scene", order, sid, ".wav")
    primary = project_dir / tts_subdir_for(lang) / filename
    if primary.is_file():
        return primary
    if lang == "en":
        legacy = project_dir / "tts" / filename
        if legacy.is_file():
            return legacy
    raise FileNotFoundError(f"Missing Zhan TTS WAV for scene {order} ({lang or 'default'}): {primary}")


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


def _punch_zoom_filter(punch: Any, target_size: tuple[int, int], cut_dur: float) -> list[str]:
    """Return optional Lanczos push-zoom + crop filters scaled over ``cut_dur``."""
    if not isinstance(punch, Mapping):
        return []
    z0 = max(1.0, min(1.45, float(punch.get("from", 1.0))))
    z1 = max(1.0, min(1.45, float(punch.get("to", punch.get("zoom", 1.0)))))
    if abs(z0 - 1.0) < 1e-3 and abs(z1 - 1.0) < 1e-3:
        return []
    w, h = target_size
    cx = max(0.1, min(0.9, float(punch.get("cx", 0.5))))
    cy = max(0.1, min(0.9, float(punch.get("cy", 0.45))))
    dur = max(0.2, cut_dur)
    z_expr = f"{z0:.4f}" if abs(z1 - z0) < 1e-4 else f"({z0:.4f}+({z1 - z0:.4f})*min(1\\,t/{dur:.3f}))"
    return [
        f"scale=w='trunc({w}*{z_expr}/2)*2':h='trunc({h}*{z_expr}/2)*2':eval=frame:flags=lanczos",
        f"crop={w}:{h}:max(0\\,(iw-{w})*{cx:.3f}):max(0\\,(ih-{h})*{cy:.3f})",
    ]


def _render_scene_cut(
    client: FlowKitClient,
    scene: dict[str, Any],
    *,
    wav: Path,
    tts_dur: float,
    cut_dur: float,
    progress_start: float,
    progress_end: float,
    prefix: str,
    target_size: tuple[int, int],
    project_dir: Path,
    trimmed_dir: Path,
    stage_dir: Path,
    overlays: dict[str, dict[str, Any]],
    localized_narration: Mapping[str, dict[str, str]],
    lang: Optional[str],
    pre_pad_s: float,
    font_size: int,
    sfx_volume: float,
    ambient_volume: float,
    narration_volume: float,
) -> Path:
    order = scene["display_order"]
    sid = scene["id"]

    src_video, already_clean = _resolve_scene_video(client, scene, prefix, project_dir, stage_dir)
    vid_dur = try_probe_duration(src_video) or 0.0

    ov = overlays.get(str(order)) or overlays.get(sid) or {}
    label_text = str(ov.get("label") or "")
    callouts = ov.get("callouts") or ()
    highlights = ov.get("highlights") or ()
    caption_text, _ = resolve_scene_narration(scene, localized_narration, lang)

    ass_text = build_scene_ass(
        caption_text,
        speech_start=pre_pad_s,
        speech_duration=tts_dur,
        scene_duration=cut_dur,
        label_text=label_text,
        callouts=callouts,
        highlights=highlights,
        progress_start=progress_start,
        progress_end=progress_end,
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
    ]
    v_filters.extend(_punch_zoom_filter(ov.get("punch"), target_size, cut_dur))
    v_filters.append(f"ass='{filter_path(ass_file)}'")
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


def _resolve_bgm_track(bgm: Optional[str], total_dur: float, stage_dir: Path) -> Optional[Path]:
    spec = (bgm or "auto").strip()
    if spec.lower() in ("none", "off", "false", "0", ""):
        return None
    if spec.lower() == "auto":
        return resolve_science_bgm() or synthesize_science_bed(
            max(6.0, total_dur + 1.5),
            stage_dir / "science_bed.wav",
        )
    custom = Path(spec)
    if not custom.is_file():
        raise FileNotFoundError(f"BGM file not found: {custom}")
    return custom


def _concat_and_loudnorm(
    rendered_clips: Sequence[Path],
    stage_dir: Path,
    final_path: Path,
    *,
    bgm: Optional[str] = "auto",
    bgm_volume: float = DEFAULT_BGM_VOLUME,
) -> None:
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
    total_dur = max(0.5, probe_duration(joined_tmp))
    bgm_file = _resolve_bgm_track(bgm, total_dur, stage_dir) if bgm_volume > 0 else None
    final_tmp = stage_dir / "final.mp4"
    if bgm_file is None:
        run_ffmpeg([
            "-i", str(joined_tmp),
            "-c:v", "copy",
            "-af", "loudnorm=I=-15:TP=-1.5:LRA=7",
            *DEFAULT_ENCODE.audio_args(),
            "-ac", "2",
            "-movflags", "+faststart",
            str(final_tmp),
        ])
    else:
        fade_in = min(0.55, total_dur * 0.2)
        fade_out = min(1.25, total_dur * 0.25)
        fade_out_st = max(0.0, total_dur - fade_out)
        filter_complex = (
            "[0:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit[fg][fg_sc];"
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{total_dur:.3f},"
            f"asetpts=PTS-STARTPTS,afade=t=in:st=0:d={fade_in:.3f},"
            f"afade=t=out:st={fade_out_st:.3f}:d={fade_out:.3f},volume={bgm_volume:.3f}[bed];"
            "[bed][fg_sc]sidechaincompress=threshold=0.025:ratio=5:attack=30:release=350[ducked];"
            "[fg][ducked]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-15:TP=-1.5:LRA=7[aout]"
        )
        run_ffmpeg([
            "-i", str(joined_tmp),
            "-stream_loop", "-1",
            "-i", str(bgm_file),
            "-filter_complex", filter_complex,
            "-map", "0:v",
            "-map", "[aout]",
            "-c:v", "copy",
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
    bgm: Optional[str] = "auto",
    bgm_volume: float = DEFAULT_BGM_VOLUME,
    overlays_path: Optional[Path] = None,
    output_path: Optional[Path] = None,
    orientation: Optional[str] = None,
    lang: Optional[str] = None,
    narration_path: Optional[Path] = None,
    client: Optional[FlowKitClient] = None,
) -> Path:
    """Trim, add documentary SFX + ducked BGM, burn animated ASS overlays, and normalize master MP4."""
    if pause_s < 0 or pre_pad_s < 0:
        raise ValueError(f"Timing pads must be non-negative, got pre_pad={pre_pad_s}, pause={pause_s}")
    if font_size <= 0:
        raise ValueError(f"Font size must be positive, got {font_size}")
    if min(sfx_volume, ambient_volume, narration_volume, bgm_volume) < 0:
        raise ValueError("Audio volume multipliers must be non-negative")

    lang_code = normalize_lang_code(lang)
    client = client or FlowKitClient()
    video, scenes, prefix = select_video_scenes(client, video_id, orientation_override=orientation)
    target_size = target_size_for(prefix)

    project_id = video["project_id"]
    project = client.request(f"/api/projects/{quote(project_id, safe='')}")
    project_dir = resolve_project_dir(client, project_id, repo_root=REPO_ROOT)
    trimmed_dir = resolve_project_dir(
        client, project_id, subdir=trimmed_subdir_for(lang_code), repo_root=REPO_ROOT
    )
    overlays = _load_overlays(project_dir, overlays_path, lang=lang_code)
    localized_narration = (
        load_localized_narration(project_dir, lang_code, custom_path=narration_path)
        if (lang_code is not None or narration_path is not None)
        else {}
    )

    scene_timings: list[tuple[dict[str, Any], Path, float, float]] = []
    for scene in scenes:
        wav = _resolve_tts_wav(project_dir, scene["display_order"], scene["id"], lang_code)
        tts_dur = probe_duration(wav)
        cut_dur = pre_pad_s + tts_dur + pause_s
        scene_timings.append((scene, wav, tts_dur, cut_dur))
    total_dur = max(0.01, sum(item[3] for item in scene_timings))

    base_slug = slugify(video.get("title") or project.get("name") or video_id)
    final_path = resolve_final_mp4_path(project_dir, base_slug, lang_code, output_path)

    with TemporaryDirectory(dir=trimmed_dir) as staging:
        stage_dir = Path(staging)
        rendered_clips: list[Path] = []
        elapsed = 0.0
        for scene, wav, tts_dur, cut_dur in scene_timings:
            p_start = elapsed / total_dur
            p_end = (elapsed + cut_dur) / total_dur
            elapsed += cut_dur
            rendered_clips.append(
                _render_scene_cut(
                    client,
                    scene,
                    wav=wav,
                    tts_dur=tts_dur,
                    cut_dur=cut_dur,
                    progress_start=p_start,
                    progress_end=p_end,
                    prefix=prefix,
                    target_size=target_size,
                    project_dir=project_dir,
                    trimmed_dir=trimmed_dir,
                    stage_dir=stage_dir,
                    overlays=overlays,
                    localized_narration=localized_narration,
                    lang=lang_code,
                    pre_pad_s=pre_pad_s,
                    font_size=font_size,
                    sfx_volume=sfx_volume,
                    ambient_volume=ambient_volume,
                    narration_volume=narration_volume,
                )
            )
        _concat_and_loudnorm(
            rendered_clips,
            stage_dir,
            final_path,
            bgm=bgm,
            bgm_volume=bgm_volume,
        )

    dims = probe_dimensions(final_path)
    dur = probe_duration(final_path)
    tag = f"[{lang_code}] " if lang_code else ""
    print(f"{tag}Master ready: {final_path} ({dims[0]}x{dims[1]}, {dur:.2f}s)", flush=True)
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
    parser.add_argument("--bgm", default="auto",
                        help="Background music: 'auto' (assets/bgm/science/ or warm science bed), 'none', or file path.")
    parser.add_argument("--bgm-volume", type=float, default=DEFAULT_BGM_VOLUME,
                        help=f"Background music level before voice ducking (default: {DEFAULT_BGM_VOLUME}).")
    parser.add_argument("--overlays", type=Path, default=None, help="Optional overlays JSON path.")
    parser.add_argument("--narration", type=Path, default=None, help="Optional localized narration JSON path.")
    parser.add_argument("--output", type=Path, default=None, help="Optional output MP4 path.")
    parser.add_argument("--orientation", choices=("VERTICAL", "HORIZONTAL"))
    parser.add_argument("--lang", action="append", default=[],
                        help="Target language(s): en, vi, both, or comma-separated (default: SCIENCE_SHORTS_LANGUAGES).")
    args = parser.parse_args()

    client = FlowKitClient()
    video, _, _ = select_video_scenes(client, args.video_id, orientation_override=args.orientation)
    project_dir = resolve_project_dir(client, video["project_id"], repo_root=REPO_ROOT)
    langs = resolve_cli_languages(args.lang, project_dir)
    if len(langs) > 1 and (args.output is not None or args.overlays is not None or args.narration is not None):
        raise ValueError("--output, --overlays, and --narration require a single --lang target.")

    for lang_code in langs:
        assemble_science_short(
            args.video_id,
            pause_s=args.pause,
            pre_pad_s=args.pre_pad,
            font_size=args.font_size,
            sfx_volume=args.sfx_volume,
            ambient_volume=args.ambient_volume,
            narration_volume=args.narration_volume,
            bgm=args.bgm,
            bgm_volume=args.bgm_volume,
            overlays_path=args.overlays,
            output_path=args.output,
            orientation=args.orientation,
            lang=lang_code,
            narration_path=args.narration,
            client=client,
        )


if __name__ == "__main__":
    main()
