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
