from __future__ import annotations

import json
from pathlib import Path

from tools import science_shorts_assemble as asm
from tools.common.ffmpeg import has_audio_stream, probe_dimensions, probe_duration, run_ffmpeg
from tools.common.media.sfx import detect_sfx_events, synthesize_sfx_track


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
