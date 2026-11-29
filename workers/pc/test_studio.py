"""studio/clipper.py (pure parts) and studio/layouts.py: no ffmpeg, no GPU, no files."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from studio import clipper, layouts, moments


def seg(start, end, text):
    return {"start": float(start), "end": float(end), "text": text}


class PickHighlights(unittest.TestCase):
    def test_a_keyword_run_of_at_least_30_seconds_becomes_a_clip(self):
        segs = [seg(0, 10, "hello everyone"), seg(10, 25, "today the gold zone is 4590"), seg(25, 45, "stop goes below it"), seg(45, 50, "bye")]
        picks = clipper.pick_highlights(segs, 5)
        self.assertEqual(len(picks), 1)
        self.assertEqual(picks[0]["start"], 10.0)
        self.assertGreaterEqual(picks[0]["end"] - picks[0]["start"], 30.0)
        self.assertEqual(picks[0]["cover"], "today the gold zone")

    def test_a_clip_never_runs_past_60_seconds(self):
        segs = [seg(i * 10, i * 10 + 10, "gold level") for i in range(12)]
        for p in clipper.pick_highlights(segs, 5):
            self.assertLessEqual(p["end"] - p["start"], 60.0)

    def test_a_keyword_burst_shorter_than_30_seconds_is_not_a_clip(self):
        self.assertEqual(clipper.pick_highlights([seg(0, 12, "gold zone"), seg(12, 20, "hello")], 5), [])

    def test_max_clips_caps_the_picks(self):
        segs = [seg(i * 35, i * 35 + 35, "gold zone") for i in range(10)]
        self.assertEqual(len(clipper.pick_highlights(segs, 3)), 3)

    def test_no_keyword_no_clip(self):
        self.assertEqual(clipper.pick_highlights([seg(0, 60, "just chatting about lunch")], 5), [])


class Srt(unittest.TestCase):
    def test_times_are_shifted_to_the_clip_start_and_formatted(self):
        out = clipper.srt([seg(100, 103.5, "first"), seg(103.5, 3700.25, "second")], offset=100.0)
        self.assertIn("1\n00:00:00,000 --> 00:00:03,500\nfirst", out)
        self.assertIn("2\n00:00:03,500 --> 01:00:00,250\nsecond", out)

    def test_a_segment_before_the_offset_clamps_to_zero(self):
        self.assertIn("00:00:00,000 -->", clipper.srt([seg(5, 8, "x")], offset=10.0))

    def test_milliseconds_round_to_nearest_and_carry(self):
        # Truncating the fraction wrote 0.29 s as ,289 and drifted every line.
        out = clipper.srt([seg(0.29, 61.9999, "x")], offset=0.0)
        self.assertIn("00:00:00,290 --> 00:01:02,000", out)


class FilterGraphs(unittest.TestCase):
    def test_every_layout_ends_in_a_1080_by_1920_video_labelled_v(self):
        for name in layouts.LAYOUTS:
            g = layouts.filter_graph(name)
            self.assertTrue(g.endswith("[v]"), name)
            self.assertIn("1080", g, name)
            self.assertIn("1920", g, name)

    def test_chart_full_fits_the_width_with_bars(self):
        g = layouts.filter_graph("chart_full")
        self.assertIn("scale=1080:-2", g)
        self.assertIn("pad=1080:1920", g)

    def test_blurred_fill_blurs_a_cropped_copy_behind_the_chart(self):
        g = layouts.filter_graph("blurred_fill")
        self.assertIn("boxblur", g)
        self.assertIn("overlay", g)
        self.assertIn("crop=1080:1920", g)

    def test_chart_face_stacks_the_chart_over_the_face_crop(self):
        g = layouts.filter_graph("chart_face", face_box=(1400, 600, 480, 360))
        self.assertIn("crop=480:360:1400:600", g)
        self.assertIn("vstack", g)

    def test_chart_face_without_a_box_uses_the_lower_right_quarter_of_the_frame(self):
        g = layouts.filter_graph("chart_face")
        self.assertIn("crop=iw/2:ih/2:iw/2:ih/2", g)

    def test_a_bad_face_box_or_an_unknown_layout_is_refused(self):
        with self.assertRaises(ValueError):
            layouts.filter_graph("chart_face", face_box=(0, 0, 0, 10))
        with self.assertRaises(ValueError):
            layouts.filter_graph("chart_face", face_box=(-5, 0, 100, 100))
        with self.assertRaises(ValueError):
            layouts.filter_graph("nope")


class Commands(unittest.TestCase):
    def test_clip_command_cuts_then_applies_the_layout(self):
        cmd = layouts.clip_command("ffmpeg", "/in/live.mp4", 12.5, 48.0, "/out/clip_1.mp4", "blurred_fill")
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertIn("-filter_complex", cmd)
        self.assertEqual(cmd[cmd.index("-ss") + 1], "12.50")
        self.assertEqual(cmd[cmd.index("-to") + 1], "48.00")
        self.assertEqual(cmd[cmd.index("-map") + 1], "[v]")
        self.assertEqual(cmd[-1], "/out/clip_1.mp4")
        self.assertIn("0:a?", cmd)  # audio kept when the source has it

    def test_end_card_text_is_escaped_for_drawtext(self):
        cmd = layouts.end_card_command("ffmpeg", "Not advice: 100% yours' own", "/out/card.mp4", seconds=3)
        vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("drawtext=", vf)
        self.assertNotIn("advice: 100%", vf)           # raw colon / percent would break the filter
        self.assertIn("\\:", vf)
        self.assertIn("\\%", vf)
        self.assertIn("anullsrc", " ".join(cmd))        # a silent track so the card can be joined
        self.assertEqual(cmd[-1], "/out/card.mp4")

    def test_joining_a_card_on_the_end_is_one_concat(self):
        cmd = layouts.append_card_command("ffmpeg", "/out/clip_1.mp4", "/out/card.mp4", "/out/clip_1_card.mp4")
        g = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("concat=n=2:v=1:a=1", g)
        self.assertEqual(cmd[-1], "/out/clip_1_card.mp4")


class RunWiring(unittest.TestCase):
    """clipper.run with ffmpeg and the GPU model replaced by stand-ins."""

    def run_clipper(self, **kw):
        calls = []
        segs = [seg(0, 40, "today gold zone is here"), seg(40, 80, "stop goes below it")]
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "live.mp4"
            src.write_bytes(b"x")
            with mock.patch.object(clipper, "_ffmpeg", return_value="ffmpeg"), \
                 mock.patch.object(clipper, "transcribe", return_value=segs), \
                 mock.patch.object(clipper.subprocess, "run", side_effect=lambda argv, **_: calls.append(list(argv))):
                result = clipper.run(src, max_clips=1, **kw)
            manifest = (Path(d) / "clips" / "live" / "clips.json").read_text()
        return calls, result, manifest

    def test_without_a_layout_the_clip_is_a_plain_cut_as_before(self):
        calls, result, _ = self.run_clipper()
        self.assertEqual(result["clips"], 1)
        self.assertFalse(any("-filter_complex" in c for c in calls))

    def test_a_layout_is_applied_to_each_clip(self):
        calls, _, manifest = self.run_clipper(layout="blurred_fill")
        graphs = [c[c.index("-filter_complex") + 1] for c in calls if "-filter_complex" in c]
        self.assertEqual(len(graphs), 1)
        self.assertIn("boxblur", graphs[0])
        self.assertIn('"layout": "blurred_fill"', manifest)

    def test_an_end_card_is_made_once_and_joined_on_every_clip(self):
        calls, _, manifest = self.run_clipper(layout="chart_full", end_text="Not financial advice.")
        self.assertEqual(sum(1 for c in calls if any("drawtext=" in a for a in c)), 1)
        self.assertEqual(sum(1 for c in calls if any("concat=n=2" in a for a in c)), 1)
        self.assertIn('"end_card": true', manifest)

    def test_a_bad_layout_stops_before_any_ffmpeg_call(self):
        calls = []
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "live.mp4"
            src.write_bytes(b"x")
            with mock.patch.object(clipper, "_ffmpeg", return_value="ffmpeg"), \
                 mock.patch.object(clipper.subprocess, "run", side_effect=lambda argv, **_: calls.append(list(argv))):
                with self.assertRaises(ValueError):
                    clipper.run(src, layout="nope")
        self.assertEqual(calls, [])

    def test_an_ass_with_word_events_is_written_next_to_the_srt(self):
        calls = []
        segs = [seg(0, 40, "today gold zone is here")]
        segs[0]["words"] = [{"start": 0.0, "end": 2.0, "word": "today"},
                            {"start": 2.0, "end": 4.0, "word": "gold"}]
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "live.mp4"
            src.write_bytes(b"x")
            with mock.patch.object(clipper, "_ffmpeg", return_value="ffmpeg"), \
                 mock.patch.object(clipper, "transcribe", return_value=segs), \
                 mock.patch.object(clipper.subprocess, "run", side_effect=lambda argv, **_: calls.append(list(argv))):
                clipper.run(src, max_clips=1)
            out = Path(d) / "clips" / "live"
            ass = (out / "clip_1.ass").read_text()
            self.assertTrue((out / "clip_1.srt").exists())
        self.assertIn("[Script Info]", ass)
        self.assertIn("Dialogue: 0,0:00:00.00,0:00:02.00,Caption,60,60,90,today", ass)


class TranscribeWords(unittest.TestCase):
    def test_word_timings_are_kept_and_the_flags_are_asked_for(self):
        class Word:
            def __init__(self, word, start, end):
                self.word, self.start, self.end = word, start, end

        class Segment:
            start, end, text = 1.0, 2.0, " gold held "
            words = [Word(" gold", 1.0, 1.4), Word(" held", 1.4, 2.0)]

        class Model:
            def __init__(self):
                self.kwargs = {}

            def transcribe(self, audio, **kwargs):
                self.kwargs = kwargs
                return [Segment()], {}

        model = Model()
        with mock.patch.object(clipper, "load_model", return_value=(model, "cpu", "int8")):
            segs = clipper.transcribe(Path("a.wav"), "en")
        self.assertTrue(model.kwargs["word_timestamps"])
        self.assertEqual(segs[0]["text"], "gold held")
        self.assertEqual([wd["word"] for wd in segs[0]["words"]], ["gold", "held"])

    def test_a_segment_without_words_still_transcribes(self):
        class Segment:
            start, end, text = 5.0, 6.0, "no timings"
            words = None

        class Model:
            def transcribe(self, audio, **kwargs):
                return [Segment()], {}

        with mock.patch.object(clipper, "load_model", return_value=(Model(), "cpu", "int8")):
            segs = clipper.transcribe(Path("a.wav"), "en")
        self.assertNotIn("words", segs[0])


class WordCaptions(unittest.TestCase):
    def test_word_timings_become_ass_events_shifted_by_the_clip_start(self):
        segs = [seg(70, 73, "gold held the zone")]
        segs[0]["words"] = [
            {"start": 70.0, "end": 70.5, "word": "gold"},
            {"start": 70.5, "end": 71.2, "word": "held"},
        ]
        ass = clipper.ass_words(segs, offset=70.0)
        self.assertIn("[Script Info]", ass)
        self.assertIn("Dialogue:", ass)
        self.assertIn("gold", ass)
        # gold 70.0-70.5 and held 70.5-71.2, shifted by the 70.0 clip start:
        # the word events carry 0:00:00.50 and 0:00:01.20, never the raw times.
        self.assertIn("0:00:00.50", ass)
        self.assertIn("0:00:00.00,0:00:00.50", ass)
        self.assertIn("0:00:00.50,0:00:01.20", ass)
        self.assertNotIn("0:01:1", ass)  # unshifted 70 s never leaks through

    def test_without_word_timings_the_segment_text_still_captions(self):
        ass = clipper.ass_words([seg(10, 12, "risk one percent")], offset=10.0)
        self.assertIn("risk one percent", ass)
        self.assertIn("Dialogue:", ass)

    def test_negative_times_are_clamped_to_zero(self):
        segs = [seg(0, 2, "hello")]
        segs[0]["words"] = [{"start": 0.2, "end": 0.9, "word": "hello"}]
        ass = clipper.ass_words(segs, offset=0.5)
        self.assertIn("0:00:00.00", ass)


class CoverThumbnail(unittest.TestCase):
    def test_the_cover_grabs_a_frame_and_draws_the_hook_text(self):
        cmd = moments.cover_command("ffmpeg", "/tmp/live.mp4", 72.5, "/tmp/cover.jpg", "Gold held 4590")
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertIn("72.50", cmd)
        self.assertIn("drawtext", " ".join(cmd))
        self.assertIn("4590", " ".join(cmd))
        self.assertEqual(cmd[-1], "/tmp/cover.jpg")

    def test_the_text_is_escaped_so_a_quote_cannot_break_the_filter(self):
        # ffmpeg does not honour \' inside a quoted drawtext value, and reads
        # ':' and '%' as syntax: the same escaping as the layout overlays.
        cmd = moments.cover_command("ffmpeg", "/tmp/live.mp4", 1, "/tmp/cover.jpg", "Don't chase: 50% off")
        vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("Don’t chase\\: 50\\% off", vf)
        self.assertEqual(vf.count("'"), 2, vf)  # only the two quotes around the text


class AssTime(unittest.TestCase):
    """The ASS clock: rounding .995 up must carry into the seconds."""

    def test_rounding_carries_into_the_seconds(self):
        self.assertEqual(clipper.ass_time(70.999), "0:01:11.00")

    def test_whole_times_and_hours(self):
        self.assertEqual(clipper.ass_time(0.0), "0:00:00.00")
        self.assertEqual(clipper.ass_time(3661.5), "1:01:01.50")

    def test_a_time_before_the_clip_start_clamps_to_zero(self):
        self.assertEqual(clipper.ass_time(-3.2), "0:00:00.00")


if __name__ == "__main__":
    unittest.main()


class WhisperComputeType(unittest.TestCase):
    """The GPU this runs on decides the compute type; the code must not assume
    the fastest one exists. A GTX 1050 Ti is compute 6.1 and has no int8_float16."""

    def test_it_falls_back_to_a_type_this_gpu_supports_and_reports_which(self):
        tried = []

        class FakeWhisper:
            def __init__(self, name, device=None, compute_type=None):
                tried.append((device, compute_type))
                if compute_type == "int8_float16":
                    raise ValueError(
                        "Requested int8_float16 compute type, but the target device or backend "
                        "do not support efficient int8_float16 computation."
                    )

        _model, device, compute_type = clipper.load_model(FakeWhisper, "small")
        self.assertEqual(device, "cuda")
        self.assertEqual(compute_type, "int8_float32", "the next type down, not a crash")
        self.assertEqual(tried[0], ("cuda", "int8_float16"), "the fast one is tried first")

    def test_when_no_gpu_type_works_it_lands_on_the_cpu(self):
        class FakeWhisper:
            def __init__(self, name, device=None, compute_type=None):
                if device == "cuda":
                    raise RuntimeError("no CUDA driver")

        _model, device, compute_type = clipper.load_model(FakeWhisper, "small")
        self.assertEqual(device, "cpu")
        self.assertIn(compute_type, clipper.COMPUTE_CANDIDATES["cpu"])

    def test_every_device_list_is_ordered_fastest_first_and_portable_last(self):
        self.assertEqual(clipper.COMPUTE_CANDIDATES["cuda"][0], "int8_float16")
        self.assertEqual(clipper.COMPUTE_CANDIDATES["cuda"][-1], "float32")
        self.assertEqual(clipper.COMPUTE_CANDIDATES["cpu"][-1], "float32")
        self.assertTrue(all(clipper.COMPUTE_CANDIDATES[d] for d in ("cuda", "cpu")))

    def test_a_missing_faster_whisper_says_so_rather_than_crashing_oddly(self):
        # Pin the import-failed state: a dev box with faster-whisper installed
        # would otherwise try to build the real model here.
        with mock.patch.object(clipper, "WhisperModel", None), self.assertRaises(RuntimeError) as cm:
            clipper.load_model(None, "small")
        self.assertIn("faster-whisper", str(cm.exception))
