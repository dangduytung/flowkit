from __future__ import annotations

import json
from pathlib import Path
import re

from tools import science_shorts_assemble as asm
from tools.common.ffmpeg import has_audio_stream, probe_dimensions, probe_duration, run_ffmpeg
from tools.common.media.sfx import detect_sfx_events, synthesize_science_bed, synthesize_sfx_track


class _FakeClient:
    def __init__(self, responses: dict):
        self.responses = responses

    def request(self, path: str, method: str = "GET", data=None, timeout_s=None):
        return self.responses[path]


def test_detect_sfx_events_matches_science_beats_and_structure():
    cues = detect_sfx_events(
        "Ice pushes against the stone.",
        video_prompt="0-3s: Thin ice cracks across shallow water. 3-6s: A heavy rock slides through soft mud.",
        scene_duration=6.5,
        include_cut_whoosh=True,
        has_label=True,
    )
    by_cat = {c.category: c.time_offset for c in cues}
    assert "cut_whoosh" in by_cat
    assert "ui_chime" in by_cat
    assert "ice_crack" in by_cat and by_cat["ice_crack"] < 3.0
    assert "water_ripple" in by_cat and by_cat["water_ripple"] < 3.0
    assert "stone_scrape" in by_cat and 3.0 <= by_cat["stone_scrape"] < 6.0
    assert all(0.0 <= c.time_offset < 6.5 for c in cues)


def test_detect_sfx_events_distributes_three_single_line_beats_and_footer():
    cues = detect_sfx_events(
        "",
        video_prompt="0-3s: Calm open lake. 3-6s: Thin glass ice cracks sharply. 6-8s: Heavy mud stone scrapes forward. Audio: dry wind.",
        scene_duration=8.0,
        include_cut_whoosh=False,
        has_label=False,
    )
    by_cat = {c.category: c.time_offset for c in cues}
    assert 3.0 <= by_cat["ice_crack"] < 6.0
    assert 6.0 <= by_cat["stone_scrape"] < 8.0
    assert "wind_air" in by_cat


def test_synthesize_sfx_track_produces_valid_wav(tmp_path):
    cues = detect_sfx_events(
        "A steel pendulum swings",
        video_prompt="0-3s: Release the latch with a sharp click.",
        scene_duration=2.0,
        include_cut_whoosh=True,
        has_label=True,
    )
    out = synthesize_sfx_track(cues, 2.0, tmp_path / "sfx.wav", assets_dir=tmp_path / "no_assets")
    assert out.is_file()
    assert abs(probe_duration(out) - 2.0) < 0.2


def test_build_scene_ass_uses_large_bold_captions_and_labels():
    ass = asm.build_scene_ass(
        "Who moved this rock? {Check} path.",
        speech_start=0.15,
        speech_duration=4.0,
        scene_duration=4.9,
        label_text="RACETRACK {PLAYA}",
        callouts=[{"text": "3-6 mm ice {panel}", "x": 540, "y": 500, "start": 0.5, "end": 3.5}],
    )
    assert "PlayResX: 1080" in ass
    assert "PlayResY: 1920" in ass
    assert "Style: Speech,Arial,76," in ass
    assert ",84,84,400,1\n" in ass
    assert "Style: Label,Arial,42," in ass
    assert "Style: Callout,Arial,48," in ass
    assert "RACETRACK (PLAYA)" in ass
    assert "3-6 mm ice (panel)" in ass
    assert r"\pos(540,500)" in ass
    assert "Who moved this rock?" in ass
    assert "(Check) path." in ass

    landscape_ass = asm.build_scene_ass(
        "Horizontal short caption.",
        speech_start=0.15,
        speech_duration=2.0,
        scene_duration=3.0,
        play_res=asm.LANDSCAPE_SIZE,
    )
    assert "PlayResX: 1920" in landscape_ass
    assert "PlayResY: 1080" in landscape_ass
    assert ",110,1\n" in landscape_ass


def test_resolve_scene_video_prefers_remote_regenerated_clip_over_stale_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(asm, "REPO_ROOT", tmp_path)
    proj_dir = tmp_path / "output/proj"
    stale_clip = proj_dir / "clips/scene_000_s0.mp4"
    stale_4k = proj_dir / "4k/scene_000_s0.mp4"
    stale_clip.parent.mkdir(parents=True)
    stale_4k.parent.mkdir(parents=True)
    stale_clip.write_bytes(b"old-clip")
    stale_4k.write_bytes(b"old-4k")

    from tools.science_shorts_media import _mark_cleaned

    _mark_cleaned(stale_clip)
    _mark_cleaned(stale_4k)

    downloaded: list[str] = []

    def fake_fetch(client, url, media_id, dest, *, is_video):
        downloaded.append(str(url))
        Path(dest).write_bytes(b"fresh-regenerated")
        return Path(dest)

    monkeypatch.setattr(asm, "_fetch_media_to_stage", fake_fetch)
    scene = {
        "id": "s0",
        "display_order": 0,
        "vertical_video_url": "https://cdn.example/new_regen.mp4",
        "vertical_video_media_id": "new-mid",
    }
    stage_dir = tmp_path / "stage"
    stage_dir.mkdir()
    resolved, already_clean = asm._resolve_scene_video(_FakeClient({}), scene, "vertical", proj_dir, stage_dir)
    assert downloaded == ["https://cdn.example/new_regen.mp4"]
    assert resolved.read_bytes() == b"fresh-regenerated"
    assert already_clean is False


def test_assemble_science_short_end_to_end_renders_1080x1920_with_sfx_and_subtitles(monkeypatch, tmp_path):
    monkeypatch.setattr(asm, "REPO_ROOT", tmp_path)
    proj_dir = tmp_path / "output/rock_short"
    (proj_dir / "clips").mkdir(parents=True)
    (proj_dir / "tts").mkdir(parents=True)

    clip0 = proj_dir / "clips/scene_000_s0.mp4"
    wav0 = proj_dir / "tts/scene_000_s0.wav"
    run_ffmpeg([
        "-f", "lavfi", "-i", "color=c=gray:s=720x1280:d=3.0:r=24",
        "-f", "lavfi", "-i", "sine=f=180:d=3.0",
        "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(clip0),
    ])
    run_ffmpeg(["-f", "lavfi", "-i", "sine=f=440:d=1.2", str(wav0)])
    (proj_dir / "overlays.json").write_text(
        json.dumps({"0": {"label": "FIELD EVIDENCE"}}), encoding="utf-8"
    )

    client = _FakeClient({
        "/api/videos/v1": {"id": "v1", "project_id": "p1", "title": "Who Moved This Rock", "orientation": "VERTICAL"},
        "/api/projects/p1": {"id": "p1", "name": "Rock Short"},
        "/api/projects/p1/output-dir": {"path": "output/rock_short"},
        "/api/scenes?video_id=v1": [{
            "id": "s0",
            "display_order": 0,
            "prompt": "A stone slides on thin ice across water.",
            "video_prompt": "0-3s: Thin ice cracks beside the stone.",
            "narrator_text": "Who moved this rock across the lakebed?",
            "vertical_video_url": clip0.resolve().as_uri(),
        }],
    })

    out = asm.assemble_science_short("v1", pause_s=0.75, pre_pad_s=0.15, client=client)
    assert out.is_file()
    assert probe_dimensions(out) == (1080, 1920)
    assert has_audio_stream(out)
    assert abs(probe_duration(out) - 2.1) < 0.35
    ass_written = proj_dir / "trimmed/scene_000.ass"
    assert "Style: Speech,Arial,76," in ass_written.read_text(encoding="utf-8")


def test_assemble_science_short_bilingual_vi_and_en_outputs(monkeypatch, tmp_path):
    monkeypatch.setattr(asm, "REPO_ROOT", tmp_path)
    proj_dir = tmp_path / "output/owl_short"
    (proj_dir / "clips").mkdir(parents=True)
    (proj_dir / "tts/vi").mkdir(parents=True)
    (proj_dir / "tts").mkdir(exist_ok=True)

    clip0 = proj_dir / "clips/scene_000_s0.mp4"
    wav_en = proj_dir / "tts/scene_000_s0.wav"
    wav_vi = proj_dir / "tts/vi/scene_000_s0.wav"
    run_ffmpeg([
        "-f", "lavfi", "-i", "color=c=gray:s=720x1280:d=3.0:r=24",
        "-f", "lavfi", "-i", "sine=f=180:d=3.0",
        "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(clip0),
    ])
    run_ffmpeg(["-f", "lavfi", "-i", "sine=f=440:d=1.0", str(wav_en)])
    run_ffmpeg(["-f", "lavfi", "-i", "sine=f=520:d=1.2", str(wav_vi)])

    (proj_dir / "overlays.json").write_text(
        json.dumps({"0": {"label": "EN LABEL"}}), encoding="utf-8"
    )
    (proj_dir / "overlays_vi.json").write_text(
        json.dumps({"0": {"label": "CÚ MÈO • GIẢI PHẪU"}}), encoding="utf-8"
    )
    (proj_dir / "narration_vi.json").write_text(
        json.dumps({"0": {"text": "Xoay đầu 270°.", "tts_text": "Xoay đầu hai trăm bảy mươi độ."}}, ensure_ascii=False),
        encoding="utf-8",
    )

    client = _FakeClient({
        "/api/videos/v1": {"id": "v1", "project_id": "p1", "title": "Owl Short", "orientation": "VERTICAL"},
        "/api/projects/p1": {"id": "p1", "name": "Owl Short"},
        "/api/projects/p1/output-dir": {"path": "output/owl_short"},
        "/api/scenes?video_id=v1": [{
            "id": "s0",
            "display_order": 0,
            "prompt": "An owl turns its head.",
            "video_prompt": "0-3s: Owl head turn.",
            "narrator_text": "How owls turn 270 degrees?",
            "vertical_video_url": clip0.resolve().as_uri(),
        }],
    })

    out_vi = asm.assemble_science_short("v1", pause_s=0.75, pre_pad_s=0.15, lang="vi", client=client)
    assert out_vi.name == "owl_short_vi_final.mp4"
    assert out_vi.is_file()
    assert probe_dimensions(out_vi) == (1080, 1920)
    assert has_audio_stream(out_vi)
    ass_vi = (proj_dir / "trimmed/vi/scene_000.ass").read_text(encoding="utf-8")
    assert "CÚ MÈO • GIẢI PHẪU" in ass_vi
    assert "Xoay đầu 270°." in re.sub(r"\{[^}]+\}", "", ass_vi)
    assert f"{asm.HIGHLIGHT_OPEN}270°{asm.HIGHLIGHT_CLOSE}" in ass_vi

    out_en = asm.assemble_science_short("v1", pause_s=0.75, pre_pad_s=0.15, lang="en", bgm="none", client=client)
    assert out_en.name == "owl_short_en_final.mp4"
    assert out_en.is_file()
    ass_en = (proj_dir / "trimmed/en/scene_000.ass").read_text(encoding="utf-8")
    assert "EN LABEL" in ass_en
    assert "How owls turn 270" in re.sub(r"\{[^}]+\}", "", ass_en)
    assert f"{asm.HIGHLIGHT_OPEN}270{asm.HIGHLIGHT_CLOSE}" in ass_en


def test_build_scene_ass_highlights_and_progress_bar():
    ass = asm.build_scene_ass(
        "Vertebral arteries sit in CT channels 10× wider without tearing.",
        speech_start=0.15,
        speech_duration=4.0,
        scene_duration=4.9,
        label_text="SCIENCE • CT SCAN",
        highlights=["arteries", "without tearing"],
        callouts=[{
            "text": "10× wider bony tunnel",
            "x": 540,
            "y": 480,
            "start": 0.4,
            "end": 3.8,
        }],
        progress_start=0.25,
        progress_end=0.50,
    )
    assert "Style: BarFill," in ass
    assert "Style: BarBg," in ass
    assert ",3,11,0,5," in ass  # Callout rounded dark translucent pill
    assert f"{asm.HIGHLIGHT_OPEN}arteries{asm.HIGHLIGHT_CLOSE}" in ass
    assert f"{asm.HIGHLIGHT_OPEN}CT{asm.HIGHLIGHT_CLOSE}" in ass
    assert f"{asm.HIGHLIGHT_OPEN}10×{asm.HIGHLIGHT_CLOSE}" in ass
    assert r"\fscx25.00\fscy100\t(0,4900,\fscx50.00)\p1" in ass
    assert "10× wider bony tunnel" in ass


def test_punch_zoom_filter_and_science_sfx_bgm_synthesis(tmp_path):
    assert asm._punch_zoom_filter(None, (1080, 1920), 6.0) == []
    assert asm._punch_zoom_filter({"zoom": 1.0}, (1080, 1920), 6.0) == []

    zoom_filters = asm._punch_zoom_filter({"from": 1.0, "to": 1.12, "cx": 0.5, "cy": 0.42}, (1080, 1920), 6.0)
    assert len(zoom_filters) == 2
    assert "eval=frame:flags=lanczos" in zoom_filters[0]
    assert "crop=1080:1920:" in zoom_filters[1]

    cues = detect_sfx_events(
        "Transparent arterial blood pulse inside CT scan neck swivel",
        video_prompt="0-3s: Rapid head whip past 270 degrees with heartbeat pulse.",
        scene_duration=5.0,
        include_cut_whoosh=True,
        has_label=True,
    )
    categories = {c.category for c in cues}
    assert "heartbeat_pulse" in categories
    assert "ct_scan_hum" in categories
    assert "motion_whoosh" in categories

    bed = synthesize_science_bed(4.0, tmp_path / "bed.wav")
    assert bed.is_file()
    assert has_audio_stream(bed)
    assert abs(probe_duration(bed) - 4.0) < 0.25


def test_chunk_caption_phrases_avoids_orphan_words_and_keeps_phrases_intact():
    owl_cards = asm.chunk_caption_phrases("How can an owl twist 270 degrees without a stroke?")
    assert all(len(card.replace(r"\N", " ").split()) >= 2 for card in owl_cards)
    assert any("270 degrees" in card.replace(r"\N", " ") for card in owl_cards)

    socket_cards = asm.chunk_caption_phrases(
        "Owls have tube-shaped eyes locked in bony sockets, so they must turn whole heads."
    )
    assert all(len(card.replace(r"\N", " ").split()) >= 2 for card in socket_cards)

    eht_cards = asm.chunk_caption_phrases(
        "Gas racing near light speed beams brighter toward us—just like real Event Horizon Telescope images."
    )
    assert all(len(card.replace(r"\N", " ").split()) >= 2 for card in eht_cards)
    assert any("Event Horizon Telescope" in card.replace(r"\N", " ") for card in eht_cards)

    vi_cards = asm.chunk_caption_phrases(
        "Khí xoáy gần tốc độ ánh sáng rực sáng về phía ta, đúng như ảnh chụp hố đen thật."
    )
    assert all(len(card.replace(r"\N", " ").split()) >= 2 for card in vi_cards)
