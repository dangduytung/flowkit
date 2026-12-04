from unittest.mock import Mock

import pytest

from tools import science_shorts_voice as voice


def test_selected_scene_uses_zhan_calm_speed_and_preserves_last_good_take_on_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("OMNIVOICE_PROFILE_ID", "other-voice")
    monkeypatch.setenv("SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID", "zhan-profile")
    monkeypatch.delenv("SCIENCE_SHORTS_OMNIVOICE_SPEED", raising=False)
    monkeypatch.setattr(voice, "REPO_ROOT", tmp_path)
    responses = {
        "/api/videos/v": {"project_id": "p"},
        "/api/scenes?video_id=v": [
            {"id": "first", "display_order": 0, "narrator_text": "Opening line."},
            {"id": "last", "display_order": 1, "narrator_text": "Closing line."},
        ],
        "/api/projects/p/output-dir": {"path": "output/project"},
    }
    client = Mock()
    client.request.side_effect = responses.__getitem__
    monkeypatch.setattr(voice, "FlowKitClient", lambda: client)

    def synthesize(text, path, *, profile_id, speed, language, engine, timeout):
        assert (text, profile_id, speed, language, engine) == (
            "Closing line.", "zhan-profile", voice.DEFAULT_SCIENCE_SHORTS_SPEED, "English", "omnivoice",
        )
        path.write_bytes(b"complete take")
        return 2.1

    monkeypatch.setattr(voice, "generate_speech", synthesize)
    voice.narrate("v", {1})
    files = list((tmp_path / "output/project/tts").iterdir())
    assert [p.name for p in files] == ["scene_001_last.wav"]

    def interrupted(text, path, **kwargs):
        path.write_bytes(b"partial take")
        raise OSError("interrupted")

    monkeypatch.setattr(voice, "generate_speech", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        voice.narrate("v", {1})
    assert files[0].read_bytes() == b"complete take"


def test_resolve_narration_speed_supports_env_and_cli_override(monkeypatch):
    monkeypatch.delenv("SCIENCE_SHORTS_OMNIVOICE_SPEED", raising=False)
    assert voice.resolve_narration_speed() == pytest.approx(0.90)
    monkeypatch.setenv("SCIENCE_SHORTS_OMNIVOICE_SPEED", "0.85")
    assert voice.resolve_narration_speed() == pytest.approx(0.85)
    assert voice.resolve_narration_speed(0.95) == pytest.approx(0.95)
    with pytest.raises(ValueError, match="positive"):
        voice.resolve_narration_speed(0.0)


def test_missing_zhan_profile_does_not_use_default(monkeypatch):
    monkeypatch.setenv("OMNIVOICE_PROFILE_ID", "other-voice")
    monkeypatch.delenv("SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID", raising=False)
    with pytest.raises(ValueError, match="SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID"):
        voice.narrate("v", set())


def test_vietnamese_narration_reads_narration_vi_and_expands_numbers(monkeypatch, tmp_path):
    import json
    from tools.common.science_shorts_lang import normalize_vietnamese_tts_text, resolve_cli_languages

    monkeypatch.setenv("SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID", "zhan-profile")
    monkeypatch.setenv("SCIENCE_SHORTS_LANGUAGES", "en,vi")
    monkeypatch.delenv("SCIENCE_SHORTS_OMNIVOICE_SPEED", raising=False)
    monkeypatch.setattr(voice, "REPO_ROOT", tmp_path)

    proj_dir = tmp_path / "output/project"
    proj_dir.mkdir(parents=True)
    (proj_dir / "narration_vi.json").write_text(json.dumps({
        "0": "Cú mèo xoay đầu 270° với lỗ xương rộng 10×.",
        "1": {"text": "Chụp CT ở đốt thứ 12.", "tts_text": "Chụp xi ti ở đốt thứ mười hai."},
    }, ensure_ascii=False), encoding="utf-8")

    assert resolve_cli_languages([], proj_dir) == ["en", "vi"]
    assert resolve_cli_languages(["vi"], proj_dir) == ["vi"]
    assert resolve_cli_languages(["en"], proj_dir) == ["en"]
    assert resolve_cli_languages(["both"], proj_dir) == ["en", "vi"]
    assert "hai trăm bảy mươi độ" in normalize_vietnamese_tts_text("xoay 270°")
    assert "mười lần" in normalize_vietnamese_tts_text("rộng 10×")
    assert "gấp hai phẩy sáu lần" in normalize_vietnamese_tts_text("rộng gấp 2,6 lần")
    assert "khoảng hai phẩy sáu lần" in normalize_vietnamese_tts_text("rộng ~2,6×")

    responses = {
        "/api/videos/v": {"project_id": "p"},
        "/api/scenes?video_id=v": [
            {"id": "s0", "display_order": 0, "narrator_text": "English hook."},
            {"id": "s1", "display_order": 1, "narrator_text": "English body."},
        ],
        "/api/projects/p/output-dir": {"path": "output/project"},
    }
    client = Mock()
    client.request.side_effect = responses.__getitem__
    monkeypatch.setattr(voice, "FlowKitClient", lambda: client)

    calls = []

    def fake_synth(text, path, *, profile_id, speed, language, engine, timeout):
        calls.append((text, language, path.parent.parent.name, path.name))
        path.write_bytes(b"wav")
        return 3.0

    monkeypatch.setattr(voice, "generate_speech", fake_synth)
    durations = voice.narrate("v", set(), lang="vi")
    assert durations == {0: 3.0, 1: 3.0}
    assert calls[0] == (
        "Cú mèo xoay đầu hai trăm bảy mươi độ với lỗ xương rộng mười lần.",
        "Vietnamese", "vi", "scene_000_s0.wav",
    )
    assert calls[1] == ("Chụp xi ti ở đốt thứ mười hai.", "Vietnamese", "vi", "scene_001_s1.wav")
    assert (proj_dir / "tts/vi/scene_000_s0.wav").is_file()
    assert (proj_dir / "tts/vi/scene_001_s1.wav").is_file()


def test_legacy_project_without_localized_files_stays_single_mode(monkeypatch, tmp_path):
    from tools.common.science_shorts_lang import resolve_cli_languages

    monkeypatch.setenv("SCIENCE_SHORTS_LANGUAGES", "en,vi")
    proj_dir = tmp_path / "output/legacy_proj"
    proj_dir.mkdir(parents=True)
    assert resolve_cli_languages([], proj_dir) == [None]
