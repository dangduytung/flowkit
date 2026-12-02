"""Procedural documentary & science SFX layering using ffmpeg lavfi filters."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Optional, Sequence

from tools.common.ffmpeg import run_ffmpeg
from tools.common.settings import REPO_ROOT

DEFAULT_SFX_DIR = REPO_ROOT / "assets" / "sfx"
DEFAULT_SCIENCE_BGM_DIR = REPO_ROOT / "assets" / "bgm" / "science"

# Non-greedy timed beat extractor: stops before the next `X-Ys` beat or `Audio:`/`SFX:` footer
# so single-line video prompts distribute SFX cues across their true timestamps.
_BEAT_HEADER_RE = r"\d+(?:\.\d+)?\s*[-–]\s*\d+(?:\.\d+)?\s*s\s*:?"
_SEGMENT_RE = re.compile(
    rf"(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)\s*s\s*:?\s*(.*?)(?=(?:{_BEAT_HEADER_RE}|\b(?:Audio|SFX)\s*:|$))",
    re.IGNORECASE | re.DOTALL,
)
_CUE_FOOTER_RE = re.compile(
    r"\b(?:SFX|Audio)\s*:\s*(.*?)(?=(?:\b(?:SFX|Audio|Negative)\s*:|$))",
    re.IGNORECASE | re.DOTALL,
)
_STRIP_FOOTER_RE = re.compile(r"\b(?:Audio|SFX|Negative)\s*:.*$", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class SfxCue:
    category: str
    time_offset: float
    gain: float = 1.0


SFX_CATALOG: dict[str, dict[str, object]] = {
    "cut_whoosh": {
        "keywords": (),
        "gain": 0.45,
        "synth": (
            "anoisesrc=d=0.42:c=pink:r=48000:a=0.35,"
            "bandpass=f=700:w=500,afade=t=in:st=0:d=0.10,afade=t=out:st=0.16:d=0.26"
        ),
    },
    "ui_chime": {
        "keywords": (),
        "gain": 0.35,
        "synth": "aevalsrc=0.35*sin(2*PI*880*t)*exp(-14*t)+0.25*sin(2*PI*1320*t)*exp(-18*t):d=0.35:s=48000",
    },
    "ice_crack": {
        "keywords": ("ice", "crack", "freeze", "frozen", "crystal", "fracture", "glass", "shatter", "snap", "brittle"),
        "gain": 0.65,
        "synth": "anoisesrc=d=0.22:c=white:r=48000:a=0.45,highpass=f=1800,lowpass=f=6000,afade=t=out:st=0.02:d=0.18",
    },
    "water_ripple": {
        "keywords": ("water", "pond", "ripple", "wave", "ocean", "liquid", "drop", "rain", "flood", "splash"),
        "gain": 0.50,
        "synth": (
            "anoisesrc=d=1.4:c=pink:r=48000:a=0.25,"
            "bandpass=f=500:w=350,afade=t=in:st=0:d=0.25,afade=t=out:st=0.9:d=0.5"
        ),
    },
    "wind_air": {
        "keywords": ("wind", "breeze", "air", "atmosphere", "sky", "playa", "desert", "dust", "gust", "storm"),
        "gain": 0.45,
        "synth": "anoisesrc=d=2.0:c=pink:r=48000:a=0.22,lowpass=f=450,afade=t=in:st=0:d=0.4,afade=t=out:st=1.3:d=0.7",
    },
    "stone_scrape": {
        "keywords": ("rock", "stone", "mud", "sand", "grind", "slide", "scrape", "furrow", "tectonic", "soil"),
        "gain": 0.55,
        "synth": (
            "anoisesrc=d=1.2:c=brown:r=48000:a=0.40,"
            "bandpass=f=180:w=140,afade=t=in:st=0:d=0.15,afade=t=out:st=0.7:d=0.5"
        ),
    },
    "mech_click": {
        "keywords": ("gear", "spring", "lever", "pendulum", "clock", "engine", "piston", "valve", "release", "click", "tick", "latch"),
        "gain": 0.65,
        "synth": "aevalsrc=0.45*sin(2*PI*1600*t)*exp(-45*t)+0.30*sin(2*PI*420*t)*exp(-30*t):d=0.20:s=48000",
    },
    "electric_spark": {
        "keywords": ("electric", "spark", "lightning", "plasma", "magnetic", "charge", "laser", "current", "volt"),
        "gain": 0.55,
        "synth": "aevalsrc=0.30*sin(2*PI*220*t)*exp(-6*t)+0.20*sin(2*PI*660*t)*exp(-10*t):d=0.60:s=48000",
    },
    "sub_swell": {
        "keywords": ("reveal", "secret", "mystery", "gravity", "space", "planet", "scale", "impact", "suddenly", "watch"),
        "gain": 0.50,
        "synth": "anoisesrc=d=1.6:c=brown:r=48000:a=0.35,lowpass=f=220,afade=t=in:st=0:d=0.4,afade=t=out:st=0.9:d=0.7",
    },
    "heartbeat_pulse": {
        "keywords": ("blood", "pulse", "heart", "artery", "arteries", "reservoir", "reservoirs", "circulation", "brain", "stroke"),
        "gain": 0.55,
        "synth": (
            "aevalsrc=0.50*sin(2*PI*56*t)*exp(-14*t)"
            "+0.32*sin(2*PI*44*max(0\\,t-0.18))*exp(-16*max(0\\,t-0.18))*gte(t\\,0.18)"
            ":d=0.85:s=48000,lowpass=f=220"
        ),
    },
    "ct_scan_hum": {
        "keywords": ("scan", "scanner", "ct", "x-ray", "xray", "contrast", "dye", "imaging", "microscope", "lens", "cutaway"),
        "gain": 0.42,
        "synth": (
            "aevalsrc=0.22*sin(2*PI*(320+70*t)*t)*sin(PI*min(1\\,t/1.2))"
            "+0.12*sin(2*PI*640*t)*exp(-3.5*t):d=1.20:s=48000,bandpass=f=480:w=420"
        ),
    },
    "motion_whoosh": {
        "keywords": ("twist", "rotate", "turn", "spin", "pivot", "swivel", "whip", "swoop", "wing", "feather", "owl"),
        "gain": 0.40,
        "synth": (
            "anoisesrc=d=0.65:c=pink:r=48000:a=0.28,"
            "bandpass=f=520:w=360,afade=t=in:st=0:d=0.18,afade=t=out:st=0.28:d=0.37"
        ),
    },
}

_CATEGORY_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    cat: tuple(re.compile(rf"\b{re.escape(str(kw))}\b", re.IGNORECASE) for kw in spec["keywords"])  # type: ignore[union-attr]
    for cat, spec in SFX_CATALOG.items()
    if spec["keywords"]
}


def _match_categories(text: str) -> list[str]:
    return [cat for cat, patterns in _CATEGORY_PATTERNS.items() if any(p.search(text) for p in patterns)]


def detect_sfx_events(
    prompt: str,
    *,
    video_prompt: str = "",
    scene_duration: float = 6.0,
    include_cut_whoosh: bool = True,
    has_label: bool = False,
) -> list[SfxCue]:
    """Detect timed documentary SFX cues from beat timestamps, explicit cues, and scene text."""
    cues: list[SfxCue] = []
    seen_recent: dict[str, float] = {}
    dur = max(0.3, float(scene_duration))
    max_t = max(0.25, dur - 0.30)

    def add(cat: str, t: float) -> None:
        clamped = round(max(0.02, min(t, max_t)), 3)
        prev = seen_recent.get(cat)
        if prev is not None and abs(clamped - prev) < 1.5:
            return
        seen_recent[cat] = clamped
        cues.append(SfxCue(cat, clamped, float(SFX_CATALOG[cat]["gain"])))

    if include_cut_whoosh:
        add("cut_whoosh", 0.02)
    if has_label:
        add("ui_chime", 0.15)

    clean_video = _STRIP_FOOTER_RE.sub("", video_prompt).strip() if video_prompt else ""
    segments = list(_SEGMENT_RE.finditer(clean_video))
    if segments:
        for seg in segments:
            start_s, end_s, body = float(seg.group(1)), float(seg.group(2)), seg.group(3)
            # Place cue cleanly inside its own beat without overrunning the trimmed clip.
            beat_t = min(max_t, start_s + 0.35 * max(0.4, end_s - start_s))
            for cat in _match_categories(body):
                add(cat, beat_t)

        # Pick up explicit Audio:/SFX: cues or still prompt categories not already covered in beats.
        footer_text = " ".join(m.group(1) for m in _CUE_FOOTER_RE.finditer(video_prompt))
        extra_cats = _match_categories(f"{footer_text} {prompt}")
        extra_idx = 0
        for cat in extra_cats:
            if cat not in seen_recent:
                add(cat, min(max_t, 0.45 * dur + extra_idx * 0.75))
                extra_idx += 1
    else:
        combined = " ".join(part for part in (clean_video, video_prompt if not clean_video else "", prompt) if part)
        for idx, cat in enumerate(_match_categories(combined)[:3]):
            add(cat, min(max_t, 0.35 + idx * 0.9))

    return cues


def _sample_override(category: str, assets_dir: Path) -> Optional[Path]:
    cat_dir = assets_dir / category
    if not cat_dir.is_dir():
        return None
    for ext in ("*.wav", "*.mp3", "*.ogg"):
        hits = sorted(cat_dir.glob(ext))
        if hits:
            return hits[0]
    return None


def synthesize_sfx_track(
    cues: Sequence[SfxCue],
    duration_s: float,
    output_wav: Path,
    *,
    assets_dir: Path = DEFAULT_SFX_DIR,
    sample_rate: int = 48000,
) -> Path:
    """Render all ``cues`` onto a stereo WAV track of ``duration_s`` seconds."""
    if duration_s <= 0:
        raise ValueError(f"SFX track duration must be positive, got {duration_s}")
    if sample_rate <= 0:
        raise ValueError(f"Sample rate must be positive, got {sample_rate}")

    output_wav = Path(output_wav)
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    dur = max(0.2, float(duration_s))

    valid_cues = [c for c in cues if c.category in SFX_CATALOG and 0.0 <= c.time_offset < dur]
    if not valid_cues:
        run_ffmpeg([
            "-f", "lavfi", "-t", f"{dur:.3f}",
            "-i", f"anullsrc=r={sample_rate}:cl=stereo",
            "-c:a", "pcm_s16le", str(output_wav),
        ])
        return output_wav

    inputs = ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", f"anullsrc=r={sample_rate}:cl=stereo"]
    chains: list[str] = []
    mix_labels = ["[0:a]"]

    for idx, cue in enumerate(valid_cues, start=1):
        delay_ms = int(round(cue.time_offset * 1000))
        sample = _sample_override(cue.category, assets_dir)
        if sample is not None:
            inputs += ["-i", str(sample)]
        else:
            inputs += ["-f", "lavfi", "-i", str(SFX_CATALOG[cue.category]["synth"])]
        chains.append(
            f"[{idx}:a]aformat=sample_rates={sample_rate}:channel_layouts=stereo,"
            f"volume={cue.gain:.2f},adelay={delay_ms}|{delay_ms}[sfx{idx}]"
        )
        mix_labels.append(f"[sfx{idx}]")

    fade_dur = min(0.08, dur * 0.15)
    fade_start = max(0.0, dur - fade_dur)
    graph = ";".join(chains) + (
        f";{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0,"
        f"afade=t=out:st={fade_start:.3f}:d={fade_dur:.3f},"
        f"alimiter=limit=0.92[aout]"
    )
    run_ffmpeg([
        *inputs,
        "-filter_complex", graph,
        "-map", "[aout]",
        "-c:a", "pcm_s16le",
        "-t", f"{dur:.3f}",
        str(output_wav),
    ])
    return output_wav


def resolve_science_bgm(bgm_dir: Path = DEFAULT_SCIENCE_BGM_DIR) -> Optional[Path]:
    """Pick an authored science BGM track from ``assets/bgm/science/`` if present."""
    if not Path(bgm_dir).is_dir():
        return None
    for ext in ("*.wav", "*.mp3", "*.m4a", "*.ogg"):
        hits = sorted(Path(bgm_dir).glob(ext))
        if hits:
            return hits[0]
    return None


def synthesize_science_bed(
    duration_s: float,
    output_wav: Path,
    *,
    sample_rate: int = 48000,
) -> Path:
    """Render a warm, subtle minor-key curiosity ambient bed for science Shorts."""
    if duration_s <= 0:
        raise ValueError(f"Science bed duration must be positive, got {duration_s}")
    if sample_rate <= 0:
        raise ValueError(f"Sample rate must be positive, got {sample_rate}")

    output_wav = Path(output_wav)
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    dur = max(0.5, float(duration_s))
    fade_in = min(0.6, dur * 0.2)
    fade_out = min(1.2, dur * 0.3)
    fade_start = max(0.0, dur - fade_out)

    # Warm D-minor/Dorian pad (D3/A3/F4/E4) + gentle 1.6 Hz curiosity pulse, filtered soft.
    expr = (
        "0.16*sin(2*PI*146.83*t)"
        "+0.11*sin(2*PI*220.00*t)"
        "+0.06*(0.5+0.5*sin(2*PI*0.18*t))*sin(2*PI*349.23*t)"
        "+0.05*(0.5+0.5*cos(2*PI*0.23*t))*sin(2*PI*329.63*t)"
        "+0.10*sin(2*PI*73.42*t)*(0.35+0.65*pow(0.5+0.5*cos(2*PI*1.6*t),6))"
    )
    af = (
        f"lowpass=f=680,highpass=f=45,"
        f"aecho=0.8:0.7:180|310:0.22|0.16,"
        f"afade=t=in:st=0:d={fade_in:.3f},"
        f"afade=t=out:st={fade_start:.3f}:d={fade_out:.3f},"
        f"alimiter=limit=0.85"
    )
    run_ffmpeg([
        "-f", "lavfi",
        "-i", f"aevalsrc='{expr}':d={dur:.3f}:s={sample_rate}:c=stereo",
        "-af", af,
        "-c:a", "pcm_s16le",
        "-t", f"{dur:.3f}",
        str(output_wav),
    ])
    return output_wav


__all__ = [
    "DEFAULT_SCIENCE_BGM_DIR",
    "DEFAULT_SFX_DIR",
    "SFX_CATALOG",
    "SfxCue",
    "detect_sfx_events",
    "resolve_science_bgm",
    "synthesize_science_bed",
    "synthesize_sfx_track",
]
