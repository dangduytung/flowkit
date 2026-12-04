"""Shared bilingual (English / Vietnamese) helpers for Science Shorts voice and assembly."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional

from tools.common.settings import env_str

SUPPORTED_LANGS: tuple[str, ...] = ("en", "vi")
OMNIVOICE_LANG_NAMES: dict[str, str] = {
    "en": "English",
    "vi": "Vietnamese",
}
_LANG_ALIASES: dict[str, str] = {
    "en": "en",
    "eng": "en",
    "english": "en",
    "vi": "vi",
    "vn": "vi",
    "vie": "vi",
    "vietnamese": "vi",
    "tieng viet": "vi",
    "tiếng việt": "vi",
}
_BOTH_TOKENS = frozenset({"both", "all", "bilingual", "en+vi", "vi+en"})

_VI_DIGITS = ("không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín")
_RANGE_RE = re.compile(r"(?<![A-Za-z0-9])(\d+)\s*[–-]\s*(\d+)(?![A-Za-z0-9])")
_DEGREE_C_RE = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*°\s*[Cc]\b")
_DEGREE_F_RE = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*°\s*[Ff]\b")
_DEGREE_RE = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*°")
_PERCENT_RE = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*%")
_MULT_RE = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*[×xX](?=\s|$|[.,;:!?)])")
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])(-?\d+(?:[.,]\d+)?)(?![A-Za-z0-9])")


def normalize_lang_code(raw: Optional[str]) -> Optional[str]:
    """Normalize a single language tag/name into ``'en'``, ``'vi'``, or ``None``."""
    if raw is None:
        return None
    cleaned = " ".join(raw.strip().lower().split())
    if not cleaned:
        return None
    code = _LANG_ALIASES.get(cleaned)
    if code is None:
        raise ValueError(f"Unsupported Science Shorts language {raw!r}; expected 'en', 'vi', or 'both'.")
    return code


def parse_lang_selection(raw: Optional[str]) -> list[str]:
    """Parse ``--lang`` or ``SCIENCE_SHORTS_LANGUAGES`` into an ordered list of language codes."""
    if raw is None or not raw.strip():
        return list(SUPPORTED_LANGS)
    tokens = [t.strip() for t in re.split(r"[,;/+|]+", raw) if t.strip()]
    selected: list[str] = []
    for tok in tokens:
        low = " ".join(tok.lower().split())
        if low in _BOTH_TOKENS:
            for code in SUPPORTED_LANGS:
                if code not in selected:
                    selected.append(code)
            continue
        code = normalize_lang_code(tok)
        if code and code not in selected:
            selected.append(code)
    return selected or list(SUPPORTED_LANGS)


def resolve_cli_languages(
    cli_langs: list[str],
    project_dir: Optional[Path] = None,
) -> list[Optional[str]]:
    """Resolve CLI ``--lang`` flags or env/project defaults for voice and assembly CLIs.

    Returns ``[None]`` for legacy single-language projects when no explicit ``--lang``
    and no localized ``narration_*.json`` / ``tts/<lang>`` assets exist.
    """
    if cli_langs:
        resolved: list[Optional[str]] = []
        for raw in cli_langs:
            for code in parse_lang_selection(raw):
                if code not in resolved:
                    resolved.append(code)
        return resolved

    env_langs = env_str("SCIENCE_SHORTS_LANGUAGES")
    if env_langs:
        requested = parse_lang_selection(env_langs)
        if project_dir is not None:
            has_localized = any(
                (project_dir / f"narration_{c}.json").is_file()
                or (project_dir / f"overlays_{c}.json").is_file()
                or (project_dir / "tts" / c).is_dir()
                for c in SUPPORTED_LANGS
            )
            if not has_localized:
                return [None]
            available = [
                c for c in requested
                if c == "en"
                or (project_dir / f"narration_{c}.json").is_file()
                or (project_dir / "tts" / c).is_dir()
            ]
            return list(available) if available else [None]
        return list(requested)

    return [None]


def load_localized_narration(
    project_dir: Path,
    lang: Optional[str],
    custom_path: Optional[Path] = None,
) -> dict[str, dict[str, str]]:
    """Load optional per-scene localized narration mapping (``narration_<lang>.json``)."""
    if custom_path is not None:
        path = Path(custom_path)
    elif lang is not None:
        path = project_dir / f"narration_{lang}.json"
    else:
        path = project_dir / "narration.json"

    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected JSON object in {path}")

    entries: dict[str, dict[str, str]] = {}
    for key, val in raw.items():
        if isinstance(val, str):
            text = val.strip()
            entries[str(key)] = {"text": text, "tts_text": ""}
        elif isinstance(val, dict):
            text = str(val.get("text") or "").strip()
            tts_text = str(val.get("tts_text") or "").strip()
            entries[str(key)] = {"text": text, "tts_text": tts_text}
    return entries


def resolve_scene_narration(
    scene: Mapping[str, Any],
    localized: Mapping[str, dict[str, str]],
    lang: Optional[str],
) -> tuple[str, str]:
    """Return ``(subtitle_text, tts_text)`` for a scene and target language."""
    order_key = str(scene["display_order"])
    sid = str(scene["id"])
    entry = localized.get(order_key) or localized.get(sid)
    if entry and entry.get("text"):
        caption = entry["text"]
        tts_text = entry.get("tts_text") or caption
        return caption, tts_text

    if lang in (None, "en"):
        fallback = str(scene.get("narrator_text") or "").strip()
        if fallback:
            return fallback, fallback

    label = OMNIVOICE_LANG_NAMES.get(lang or "", lang or "default")
    raise ValueError(
        f"Scene {order_key} ({sid}) is missing {label} narration "
        f"(set narration_{lang}.json or scene narrator_text)."
    )


def _read_vi_hundreds(n: int, *, full: bool) -> str:
    hundreds, rem = divmod(n, 100)
    tens, ones = divmod(rem, 10)
    parts: list[str] = []
    if hundreds > 0 or full:
        parts.append(f"{_VI_DIGITS[hundreds]} trăm")
        if tens == 0 and ones > 0:
            parts.append("linh")
    if tens > 1:
        parts.append(f"{_VI_DIGITS[tens]} mươi")
        if ones == 1:
            parts.append("mốt")
        elif ones == 4:
            parts.append("tư")
        elif ones == 5:
            parts.append("lăm")
        elif ones > 0:
            parts.append(_VI_DIGITS[ones])
    elif tens == 1:
        parts.append("mười")
        if ones == 5:
            parts.append("lăm")
        elif ones > 0:
            parts.append(_VI_DIGITS[ones])
    elif ones > 0:
        parts.append(_VI_DIGITS[ones])
    return " ".join(parts)


def int_to_vietnamese(n: int) -> str:
    """Convert an integer into spoken Vietnamese words."""
    if n < 0:
        return f"âm {int_to_vietnamese(-n)}"
    if n == 0:
        return _VI_DIGITS[0]

    units = ("", "nghìn", "triệu", "tỷ")
    groups: list[int] = []
    val = n
    while val > 0:
        groups.append(val % 1000)
        val //= 1000

    parts: list[str] = []
    highest = len(groups) - 1
    for idx in range(highest, -1, -1):
        grp = groups[idx]
        if grp == 0:
            continue
        text = _read_vi_hundreds(grp, full=(idx < highest))
        suffix = f" {units[idx]}" if units[idx] else ""
        parts.append(f"{text}{suffix}")
    return " ".join(parts)


def number_to_vietnamese(raw: str) -> str:
    """Convert an integer or decimal token (e.g. ``'270'``, ``'3.5'``) to Vietnamese words."""
    token = raw.strip()
    if not token:
        return raw
    neg = token.startswith("-")
    if neg:
        token = token[1:]
    if "," in token or "." in token:
        sep = "," if "," in token else "."
        whole_str, frac_str = token.split(sep, 1)
        whole = int_to_vietnamese(int(whole_str or "0"))
        if len(frac_str) <= 2 and not frac_str.startswith("0"):
            frac = int_to_vietnamese(int(frac_str))
        else:
            frac = " ".join(_VI_DIGITS[int(ch)] for ch in frac_str)
        spoken = f"{whole} phẩy {frac}"
    else:
        spoken = int_to_vietnamese(int(token))
    return f"âm {spoken}" if neg else spoken


_ORDINAL_RE = re.compile(r"\b(thứ)\s+(1|4)\b", re.IGNORECASE)
_APPROX_RE = re.compile(r"(?:~|≈)\s*(?=-?\d)")


def normalize_vietnamese_tts_text(text: str) -> str:
    """Expand digits, degree symbols, percentages, and multipliers so OmniVoice speaks pure Vietnamese."""
    out = _APPROX_RE.sub("khoảng ", text)
    out = _ORDINAL_RE.sub(lambda m: f"{m.group(1)} {'nhất' if m.group(2) == '1' else 'tư'}", out)
    out = _DEGREE_C_RE.sub(lambda m: f"{number_to_vietnamese(m.group(1))} độ xê", out)
    out = _DEGREE_F_RE.sub(lambda m: f"{number_to_vietnamese(m.group(1))} độ ép", out)
    out = _DEGREE_RE.sub(lambda m: f"{number_to_vietnamese(m.group(1))} độ", out)
    out = _PERCENT_RE.sub(lambda m: f"{number_to_vietnamese(m.group(1))} phần trăm", out)
    out = _MULT_RE.sub(lambda m: f"{number_to_vietnamese(m.group(1))} lần", out)
    out = _RANGE_RE.sub(lambda m: f"{int_to_vietnamese(int(m.group(1)))} đến {int_to_vietnamese(int(m.group(2)))}", out)
    out = _NUMBER_RE.sub(lambda m: number_to_vietnamese(m.group(1)), out)
    return " ".join(out.split())


def tts_subdir_for(lang: Optional[str]) -> str:
    """Relative TTS subdirectory under the project output directory."""
    return f"tts/{lang}" if lang else "tts"


def trimmed_subdir_for(lang: Optional[str]) -> str:
    """Relative trimmed-cuts subdirectory under the project output directory."""
    return f"trimmed/{lang}" if lang else "trimmed"


def resolve_overlays_path(project_dir: Path, lang: Optional[str], custom_path: Optional[Path] = None) -> Optional[Path]:
    """Resolve localized ``overlays_<lang>.json`` with fallback to ``overlays.json``."""
    if custom_path is not None:
        return custom_path if Path(custom_path).is_file() else None
    if lang:
        localized = project_dir / f"overlays_{lang}.json"
        if localized.is_file():
            return localized
    fallback = project_dir / "overlays.json"
    return fallback if fallback.is_file() else None


def resolve_final_mp4_path(project_dir: Path, slug: str, lang: Optional[str], output_path: Optional[Path] = None) -> Path:
    """Resolve output master MP4 path separated cleanly by language when ``lang`` is set."""
    if output_path is not None:
        return Path(output_path)
    base = slug or "science_short"
    suffix = f"_{lang}_final.mp4" if lang else "_final.mp4"
    return project_dir / f"{base}{suffix}"
