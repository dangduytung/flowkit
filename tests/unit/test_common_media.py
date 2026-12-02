"""Pure-function tests for tools.common.media and tools.common.ffmpeg (no rendering)."""
import random

import pytest

from tools.common.constants import VERTICAL_720P
from tools.common.media.flowmark import flow_watermark_filter
from tools.common.ffmpeg import EncodeProfile, delogo_filter
from tools.common.media import assembler
from tools.common.media.cover import format_cover_text
from tools.common.media.cutplanner import MIN_SLICE_SECONDS, plan_subclip_starts
from tools.common.models import SceneDefinition


class TestPlanSubclipStarts:
    @staticmethod
    def _assert_invariants(starts, total, n):
        assert len(starts) == n
        assert starts[0] == 0.0
        assert all(b > a for a, b in zip(starts, starts[1:], strict=False)), starts
        assert all(0.0 <= s < total for s in starts), starts

    def test_degenerate_inputs(self):
        assert plan_subclip_starts([], 10.0, 0) == []
        assert plan_subclip_starts([], 0.0, 3) == [0.0, 0.0, 0.0]
        assert plan_subclip_starts([0.0, 10.0], 10.0, 1) == [0.0]

    def test_fitting_narration_gets_full_slices(self):
        durations = [5.4, 5.4, 5.4, 5.4]
        starts = plan_subclip_starts([0.0, 5.8, 10.9, 16.2, 23.0], 23.0, 4, durations)
        self._assert_invariants(starts, 23.0, 4)
        ends = starts[1:] + [23.0]
        assert all(end - start >= d - 1e-6 for start, end, d in zip(starts, ends, durations, strict=True))

    def test_fitting_narration_snaps_forward_to_cuts(self):
        starts = plan_subclip_starts([0.0, 4.5, 9.2, 30.0], 30.0, 3, [4.0, 4.0, 4.0])
        assert starts == [0.0, 4.5, 9.2]

    def test_snapping_never_starves_later_scenes(self):
        # A cut just inside the window would leave no room for scene 3; it must be skipped.
        starts = plan_subclip_starts([0.0, 4.9, 12.0], 12.0, 3, [4.0, 4.0, 4.0])
        assert starts == [0.0, 4.0, 8.0]

    def test_regression_short_video_never_repeats_start(self):
        """Old fallback could return a start <= the previous one (zero-length slice)."""
        # The previous planner returned [0.0, 1.0, 1.5, 2.0, 2.0] here.
        starts = plan_subclip_starts([0.0, 2.5], 2.5, 5, [5.0] * 5)
        self._assert_invariants(starts, 2.5, 5)

    @pytest.mark.parametrize("seed", range(200))
    def test_random_inputs_keep_invariants(self, seed):
        rng = random.Random(seed)
        total = rng.uniform(1.0, 60.0)
        n = rng.randint(2, 8)
        cuts = sorted({0.0, total, *(rng.uniform(0, total) for _ in range(rng.randint(0, 25)))})
        durations = [rng.uniform(1.0, 9.0) for _ in range(n)] if rng.random() < 0.8 else None
        starts = plan_subclip_starts(cuts, total, n, durations)
        self._assert_invariants(starts, total, n)
        if durations is None or sum(durations) > total:
            min_slice = min(MIN_SLICE_SECONDS, total / n)
            slices = [b - a for a, b in zip(starts, starts[1:] + [total], strict=True)]
            assert min(slices) >= min_slice - 0.011  # rounding to 2 decimals
        else:
            ends = starts[1:] + [total]
            assert all(e - s >= d - 0.011 for s, e, d in zip(starts, ends, durations, strict=True))


class TestAssemblerBuilders:
    def test_scene_duration_precedence(self):
        assert assembler.scene_duration(3.0, True, 9.0, 7.0, 0.4) == pytest.approx(3.4)
        assert assembler.scene_duration(None, False, 9.0, 7.0, 0.4) == 9.0
        assert assembler.scene_duration(None, False, None, 7.0, 0.4) == 7.0
        assert assembler.scene_duration(None, False, None, 0.0, 0.4) == assembler.DEFAULT_SCENE_SECONDS

    def test_short_clip_is_stretched_not_looped(self):
        filters = assembler.fit_duration_filters(4.0, 5.0, 30)
        assert filters[0] == "setpts=1.2500*(PTS-STARTPTS)"
        assert not any("loop" in f or "tpad" in f for f in filters)

    def test_much_shorter_clip_holds_last_frame_for_the_whole_gap(self):
        """tpad used to be capped at 10s, leaving long scenes short."""
        filters = assembler.fit_duration_filters(2.0, 20.0, 30)
        tpad = next(f for f in filters if f.startswith("tpad"))
        assert float(tpad.split("stop_duration=")[1]) >= 18.0
        assert "trim=duration=20.00" in filters

    def test_long_clip_is_trimmed(self):
        assert assembler.fit_duration_filters(9.0, 5.0, 30) == ["setpts=PTS-STARTPTS", "trim=duration=5.00", "fps=fps=30"]

    def test_delogo_filters_combine_flow_and_custom(self):
        assert assembler.delogo_filters(True, "delogo=x=1:y=2:w=3:h=4") == [
            flow_watermark_filter(),
            "delogo=x=1:y=2:w=3:h=4",
        ]
        assert assembler.delogo_filters(False, None) == []

    def test_look_filters_follow_output_spec(self):
        crop = assembler.look_filters(VERTICAL_720P)[0]
        assert crop.endswith(f"scale={VERTICAL_720P.width}:{VERTICAL_720P.height}")

    @pytest.mark.parametrize(
        "ambient,finishing,expected_inputs",
        [(True, True, "[voc][amb][room]amix=inputs=3"), (False, True, "[voc][room]amix=inputs=2"), (True, False, "[voc][amb]amix=inputs=2")],
    )
    def test_audio_mix_graph(self, ambient, finishing, expected_inputs):
        graph = assembler.audio_mix_graph("null", ambient=ambient, finishing=finishing, sample_rate=48000)
        assert expected_inputs in graph  # narration first: the mix lasts as long as the voice
        assert ("equalizer" in graph) == finishing

    def test_narration_longer_than_clip_audio_is_not_cut(self, tmp_path):
        """A 2 s Flow clip with its own audio under 4 s of narration must yield a ~4 s scene."""
        from tools.common.ffmpeg import probe_duration, run_ffmpeg

        clip, voice = tmp_path / "clip.mp4", tmp_path / "voice.wav"
        run_ffmpeg(["-f", "lavfi", "-i", "color=c=gray:s=320x568:d=2:r=25", "-f", "lavfi", "-i", "sine=f=300:d=2",
                    "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(clip)])
        run_ffmpeg(["-f", "lavfi", "-i", "sine=f=600:d=4", str(voice)])
        out = assembler.assemble_scene_clip(clip, voice, tmp_path / "out.mp4", pad_tail=0.3, remove_watermark=False)
        assert probe_duration(out) >= 4.0

    def test_voiceover_script_timecodes(self):
        scenes = [
            SceneDefinition(id=1, name="A", kind="FLOW_AI", narrator_text="Một", overlay_title="T1", overlay_subtitle=""),
            SceneDefinition(id=2, name="B", kind="FLOW_AI", narrator_text="Hai", overlay_title="", overlay_subtitle="S2"),
        ]
        text = assembler.render_voiceover_script(scenes, {1: 61.0}, "SP", heading="HEAD", default_scene_seconds=4.0)
        assert "🎙️ HEAD (VOICEOVER SCRIPT)" in text
        assert "[00:00 - 01:01] (61.00s) — A" in text
        assert "[01:01 - 01:05] (4.00s) — B" in text
        assert "Tổng thời lượng: 01:05 (65.0s)" in text


class TestFfmpegHelpers:
    @pytest.mark.parametrize(
        "spec,expected",
        [
            ("x=1:y=2:w=3:h=4", "delogo=x=1:y=2:w=3:h=4"),
            ("delogo=x=1:y=2:w=3:h=4", "delogo=x=1:y=2:w=3:h=4"),
            ("  ", None),
            (None, None),
        ],
    )
    def test_delogo_filter(self, spec, expected):
        assert delogo_filter(spec) == expected

    def test_encode_profile_metadata_toggle(self):
        assert EncodeProfile().container_args() == ["-map_metadata", "-1", "-fflags", "+bitexact"]
        assert EncodeProfile(strip_metadata=False).container_args() == []


class TestCoverText:
    @pytest.mark.parametrize("max_chars", [10, 15, 20, 26, 34])
    def test_never_exceeds_limit_and_keeps_question_mark(self, max_chars):
        res = format_cover_text("Bạn có đang gặp phiền toái với đống quần áo cồng kềnh mỗi ngày?", max_chars)
        assert len(res) <= max_chars
        assert res.endswith("?")
        assert not res[:-1].endswith(" ")

    def test_short_text_unchanged_but_upper(self):
        assert format_cover_text("móc dán tường", 34) == "MÓC DÁN TƯỜNG"


class TestFlowWatermarkMask:
    def test_mask_covers_the_measured_sparkle_only(self, tmp_path):
        from tools.common.media.flowmark import flow_watermark_mask

        mask = flow_watermark_mask(720, 1280, tmp_path).read_bytes()
        header_end = mask.index(b"255\n") + 4
        pixels = mask[header_end:]
        assert len(pixels) == 720 * 1280
        on = [(i % 720, i // 720) for i, v in enumerate(pixels) if v]
        xs, ys = [p[0] for p in on], [p[1] for p in on]
        # Measured sparkle spans x 576-623, y 1136-1183; the mask must cover it with a small margin.
        assert min(xs) <= 576 and max(xs) >= 623 and min(ys) <= 1136 and max(ys) >= 1183
        assert max(xs) - min(xs) < 70 and max(ys) - min(ys) < 70
        assert pixels[1160 * 720 + 600] == 255 and pixels[1140 * 720 + 580] == 0  # centre on, star notch off

    def test_mask_scales_with_frame_size(self, tmp_path):
        from tools.common.media.flowmark import flow_watermark_mask

        data = flow_watermark_mask(1080, 1920, tmp_path).read_bytes()
        assert data.startswith(b"P5\n1080 1920\n255\n")

    def test_removelogo_filter_runs_in_ffmpeg(self, tmp_path):
        from tools.common.ffmpeg import run_ffmpeg
        from tools.common.media.flowmark import flow_watermark_filter

        out = tmp_path / "f.png"
        run_ffmpeg(["-f", "lavfi", "-i", "color=c=gray:s=720x1280:d=0.1", "-vf", flow_watermark_filter(), "-frames:v", "1", str(out)])
        assert out.stat().st_size > 0

    def test_image_mask_covers_portrait_and_landscape_corners(self, tmp_path):
        from tools.common.media.flowmark import image_watermark_mask

        for w, h, cx, cy in ((768, 1376, 672, 1280), (1376, 768, 1280, 672)):
            mask = image_watermark_mask(w, h, tmp_path).read_bytes()
            header_end = mask.index(b"255\n") + 4
            pixels = mask[header_end:]
            assert len(pixels) == w * h
            assert pixels[cy * w + cx] == 255
            assert pixels[(cy - 22) * w + (cx - 22)] == 0

    def test_landscape_video_mask_anchors_bottom_right_corner(self, tmp_path):
        from tools.common.media.flowmark import flow_watermark_mask

        mask = flow_watermark_mask(1280, 720, tmp_path).read_bytes()
        header_end = mask.index(b"255\n") + 4
        pixels = mask[header_end:]
        assert pixels[600 * 1280 + 1160] == 255
        assert pixels[570 * 1280 + 1130] == 0

    def test_remove_image_and_video_watermark_round_trip(self, tmp_path):
        from tools.common.ffmpeg import has_audio_stream, probe_dimensions, run_ffmpeg
        from tools.common.media.flowmark import remove_image_watermark, remove_video_watermark

        img_in = tmp_path / "still.png"
        img_out = tmp_path / "still_clean.jpg"
        run_ffmpeg([
            "-f", "lavfi", "-i", "color=c=black:s=768x1376:d=0.1",
            "-vf", "drawbox=x=660:y=1268:w=24:h=24:color=white:t=fill",
            "-frames:v", "1", str(img_in),
        ])
        remove_image_watermark(img_in, img_out)
        assert probe_dimensions(img_out) == (768, 1376)
        # Verify the white box inside the sparkle mask was repainted dark.
        raw_pgm = tmp_path / "check_img.pgm"
        run_ffmpeg(["-i", str(img_out), "-vf", "crop=8:8:668:1276,format=gray", str(raw_pgm)])
        px = raw_pgm.read_bytes().split(b"255\n", 1)[1]
        assert max(px) < 30

        # Nano Banana 2.1 (BELUGA) places the sparkle at 128px from bottom-right instead of 96px.
        beluga_in = tmp_path / "beluga.png"
        beluga_out = tmp_path / "beluga_clean.jpg"
        run_ffmpeg([
            "-f", "lavfi", "-i", "color=c=black:s=768x1376:d=0.1",
            "-vf", "drawbox=x=628:y=1236:w=24:h=24:color=white:t=fill",
            "-frames:v", "1", str(beluga_in),
        ])
        remove_image_watermark(beluga_in, beluga_out)
        beluga_pgm = tmp_path / "check_beluga.pgm"
        run_ffmpeg(["-i", str(beluga_out), "-vf", "crop=8:8:636:1244,format=gray", str(beluga_pgm)])
        bpx = beluga_pgm.read_bytes().split(b"255\n", 1)[1]
        assert max(bpx) < 30

        # Nano Banana 2.1 AI pill badge at bottom-right (around x=686..740, y=1308..1344).
        pill_in = tmp_path / "pill.png"
        pill_out = tmp_path / "pill_clean.jpg"
        run_ffmpeg([
            "-f", "lavfi", "-i", "color=c=black:s=768x1376:d=0.1",
            "-vf", "drawbox=x=695:y=1314:w=36:h=22:color=white:t=fill",
            "-frames:v", "1", str(pill_in),
        ])
        remove_image_watermark(pill_in, pill_out)
        pill_pgm = tmp_path / "check_pill.pgm"
        run_ffmpeg(["-i", str(pill_out), "-vf", "crop=12:8:706:1321,format=gray", str(pill_pgm)])
        ppx = pill_pgm.read_bytes().split(b"255\n", 1)[1]
        assert max(ppx) < 30

        vid_in = tmp_path / "clip.mp4"
        vid_out = tmp_path / "clip_clean.mp4"
        run_ffmpeg([
            "-f", "lavfi", "-i", "color=c=black:s=720x1280:d=0.4:r=10",
            "-f", "lavfi", "-i", "sine=f=440:d=0.4",
            "-vf", "drawbox=x=588:y=1148:w=24:h=24:color=white:t=fill",
            "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(vid_in),
        ])
        remove_video_watermark(vid_in, vid_out)
        assert probe_dimensions(vid_out) == (720, 1280)
        assert has_audio_stream(vid_out)
        vid_pgm = tmp_path / "check_vid.pgm"
        run_ffmpeg(["-i", str(vid_out), "-frames:v", "1", "-vf", "crop=8:8:596:1156,format=gray", str(vid_pgm)])
        vpx = vid_pgm.read_bytes().split(b"255\n", 1)[1]
        assert max(vpx) < 30

    def test_truncated_pgm_does_not_crash_image_detector(self, tmp_path):
        import pytest
        from tools.common.media.flowmark import _read_pgm_gray, image_watermark_filter_for

        bad_pgm = tmp_path / "bad.pgm"
        bad_pgm.write_bytes(b"P5 10")
        with pytest.raises(ValueError, match="Truncated PGM"):
            _read_pgm_gray(bad_pgm)
        assert "removelogo=" in image_watermark_filter_for(tmp_path / "missing.jpg")
