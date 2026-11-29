from __future__ import annotations

import urllib.error
from pathlib import Path

import pytest

from tools import science_shorts_media as media


class _FakeClient:
    def __init__(self, responses: dict | None = None):
        self.responses = dict(responses or {})
        self.uploads: list[tuple[Path, str]] = []
        self.patches: list[tuple[str, dict]] = []
        self.upload_counter = 0

    def request(self, path: str, method: str = "GET", data=None, timeout_s=None):
        if method == "PATCH":
            self.patches.append((path, data))
            return {}
        return self.responses[path]

    def patch(self, path: str, data: dict):
        return self.request(path, method="PATCH", data=data)

    def upload_image(self, image_path: Path, project_id: str = "") -> str:
        self.upload_counter += 1
        self.uploads.append((Path(image_path), project_id))
        return f"clean-mid-{self.upload_counter}"


def _copy_cleaner(marker: bytes):
    def _clean(src: Path, dst: Path) -> Path:
        dst.write_bytes(src.read_bytes() + marker)
        return dst
    return _clean


def test_clean_refs_downloads_cleans_reuploads_and_skips_when_already_cleaned(monkeypatch, tmp_path):
    monkeypatch.setattr(media, "REPO_ROOT", tmp_path)
    src_a = tmp_path / "raw_a.jpg"
    src_a.write_bytes(b"img-a")

    entities = [
        {"id": "c1", "name": "Rock", "media_id": "raw-m1", "reference_image_url": "https://cdn.example/a.jpg"},
    ]
    client = _FakeClient({
        "/api/projects/p1/characters": entities,
        "/api/projects/p1/output-dir": {"path": "output/proj"},
    })

    def fake_download(url, dest):
        assert url == "https://cdn.example/a.jpg"
        Path(dest).write_bytes(src_a.read_bytes())
        return Path(dest)

    monkeypatch.setattr(media, "download", fake_download)

    cleaned = media.clean_refs("p1", client=client, cleaner=_copy_cleaner(b":clean"))
    expected = tmp_path / "output/proj/refs/ref_000_c1.jpg"
    assert len(cleaned) == 1
    assert expected.read_bytes() == b"img-a:clean"
    assert client.uploads == [(expected, "p1")]
    assert client.patches == [
        ("/api/characters/c1", {"media_id": "clean-mid-1", "reference_image_url": expected.resolve().as_uri()}),
    ]

    # Subsequent run sees the local cleaned URI + matching marker and skips re-upload.
    entities[0]["media_id"] = "clean-mid-1"
    entities[0]["reference_image_url"] = expected.resolve().as_uri()
    assert media.clean_refs("p1", client=client, cleaner=_copy_cleaner(b":clean")) == []
    assert len(client.uploads) == 1


def test_clean_stills_handles_expired_url_fallback_and_scene_selection(monkeypatch, tmp_path):
    monkeypatch.setattr(media, "REPO_ROOT", tmp_path)
    scenes = [
        {
            "id": "s0",
            "display_order": 0,
            "vertical_image_url": "https://expired.example/s0.png",
            "vertical_image_media_id": "orig-m0",
        },
        {
            "id": "s1",
            "display_order": 1,
            "vertical_image_url": "https://cdn.example/s1.jpg",
            "vertical_image_media_id": "orig-m1",
        },
    ]
    client = _FakeClient({
        "/api/videos/v1": {"project_id": "p1", "orientation": "VERTICAL"},
        "/api/scenes?video_id=v1": scenes,
        "/api/projects/p1/output-dir": {"path": "output/proj"},
        "/api/flow/media/orig-m0": {"image": {"generatedImage": {"fifeUrl": "https://fresh.example/s0.png"}}},
    })

    def fake_download(url, dest):
        if "expired" in url:
            raise urllib.error.URLError("403 Forbidden")
        Path(dest).write_bytes(b"still-0")
        return Path(dest)

    monkeypatch.setattr(media, "download", fake_download)

    with pytest.raises(ValueError, match="Unknown scene orders"):
        media.clean_stills("v1", {99}, client=client, cleaner=_copy_cleaner(b":clean"))

    cleaned = media.clean_stills("v1", {0}, client=client, cleaner=_copy_cleaner(b":clean"))
    expected = tmp_path / "output/proj/scenes/still_000_s0.png"
    assert len(cleaned) == 1
    assert expected.read_bytes() == b"still-0:clean"
    assert client.patches == [
        ("/api/scenes/s0", {
            "vertical_image_media_id": "clean-mid-1",
            "vertical_image_url": expected.resolve().as_uri(),
        }),
    ]


def test_clean_videos_cleans_remote_clip_and_local_unmarked_4k(monkeypatch, tmp_path):
    monkeypatch.setattr(media, "REPO_ROOT", tmp_path)
    raw_4k = tmp_path / "output/proj/4k/scene_000_s0.mp4"
    raw_4k.parent.mkdir(parents=True, exist_ok=True)
    raw_4k.write_bytes(b"raw-4k")

    scenes = [
        {
            "id": "s0",
            "display_order": 0,
            "vertical_video_url": "https://cdn.example/v0.mp4",
            "vertical_video_media_id": "vm0",
            "vertical_upscale_url": "output/proj/4k/scene_000_s0.mp4",
            "vertical_upscale_media_id": "um0",
        },
    ]
    client = _FakeClient({
        "/api/videos/v1": {"project_id": "p1", "orientation": "VERTICAL"},
        "/api/scenes?video_id=v1": scenes,
        "/api/projects/p1/output-dir": {"path": "output/proj"},
    })
    monkeypatch.setattr(media, "download", lambda url, dest: Path(dest).write_bytes(b"raw-720") or Path(dest))

    cleaned = media.clean_videos("v1", client=client, cleaner=_copy_cleaner(b":clean"))
    clip_720 = tmp_path / "output/proj/clips/scene_000_s0.mp4"
    assert [c["kind"] for c in cleaned] == ["video", "upscale"]
    assert clip_720.read_bytes() == b"raw-720:clean"
    assert raw_4k.read_bytes() == b"raw-4k:clean"
    assert client.patches == [
        ("/api/scenes/s0", {
            "vertical_video_url": clip_720.resolve().as_uri(),
            "vertical_upscale_url": raw_4k.resolve().as_uri(),
        }),
    ]

    # Second run skips both cleaned clips; regenerating 4K invalidates marker and re-cleans only 4K.
    scenes[0]["vertical_video_url"] = clip_720.resolve().as_uri()
    scenes[0]["vertical_upscale_url"] = raw_4k.resolve().as_uri()
    assert media.clean_videos("v1", client=client, cleaner=_copy_cleaner(b":clean")) == []

    raw_4k.write_bytes(b"regen-4k")
    re_cleaned = media.clean_videos("v1", client=client, cleaner=_copy_cleaner(b":clean"))
    assert [c["kind"] for c in re_cleaned] == ["upscale"]
    assert raw_4k.read_bytes() == b"regen-4k:clean"

    # When 4K was cascade-cleared on the server, orphan 4k/ file on disk is ignored,
    # and HORIZONTAL cleans into its own non-colliding filename.
    scenes[0]["vertical_upscale_url"] = None
    scenes[0]["vertical_upscale_media_id"] = None
    assert media.clean_videos("v1", client=client, cleaner=_copy_cleaner(b":clean")) == []

    scenes[0]["horizontal_video_url"] = "https://cdn.example/h0.mp4"
    scenes[0]["horizontal_video_media_id"] = "hm0"
    horiz = media.clean_videos("v1", orientation="HORIZONTAL", client=client, cleaner=_copy_cleaner(b":clean"))
    assert [Path(h["path"]).name for h in horiz] == ["scene_horizontal_000_s0.mp4"]
