"""Unit tests for twinos_worker.py that need no network and no keyring."""

from __future__ import annotations

import csv
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("TWINOS_URL", "https://example.invalid")
os.environ.setdefault("TWINOS_WORKER_KEY", "twk_pc_worker_" + "0" * 40)

import twinos_worker as w  # noqa: E402


class FakeApi:
    def __init__(self, status=200, body=None):
        self.calls = []
        self.status, self.body = status, body or {"ok": True}

    def call(self, path, body=None, method="POST", idempotency_key=None):
        self.calls.append((path, body, idempotency_key))
        return self.status, self.body

    def result(self, job_id, ok, result=None, error=None):
        self.calls.append(("jobs/result", {"job_id": job_id, "ok": ok, "result": result, "error": error}, None))


class FindRecordingTests(unittest.TestCase):
    def make(self, names):
        d = Path(tempfile.mkdtemp())
        for n in names:
            (d / n).write_bytes(b"x")
        return d

    def test_the_file_with_the_date_and_the_platform_wins(self):
        d = self.make(["live_2026-09-30_telegram.mp4", "live_2026-09-30_tiktok.mp4", "live_2026-09-29_tiktok.mp4"])
        self.assertEqual(w.find_recording(d, "tiktok", "2026-09-30").name, "live_2026-09-30_tiktok.mp4")

    def test_a_compact_date_matches_too(self):
        d = self.make(["tiktok-live-20260930-2100.mkv"])
        self.assertEqual(w.find_recording(d, "tiktok", "2026-09-30").name, "tiktok-live-20260930-2100.mkv")

    def test_with_only_the_date_the_newest_file_is_used(self):
        d = self.make(["a_2026-09-30.mp4", "b_2026-09-30.mp4"])
        old = d / "a_2026-09-30.mp4"
        os.utime(old, (1, 1))
        self.assertEqual(w.find_recording(d, "tiktok", "2026-09-30").name, "b_2026-09-30.mp4")

    def test_nothing_for_that_day_is_none_and_other_file_types_are_ignored(self):
        d = self.make(["notes_2026-09-30.txt", "live_2026-10-01.mp4"])
        self.assertIsNone(w.find_recording(d, "tiktok", "2026-09-30"))
        self.assertIsNone(w.find_recording(Path("/nonexistent-dir"), "tiktok", "2026-09-30"))


class KeyringTests(unittest.TestCase):
    def test_env_override_wins(self):
        self.assertEqual(w.keyring("url"), "https://example.invalid")

    def test_missing_optional_is_empty(self):
        with mock.patch("subprocess.run", side_effect=OSError):
            self.assertEqual(w.keyring("nope", required=False), "")


class ApiHeaderTests(unittest.TestCase):
    """The gateway admits only JWTs: the anon key rides on Authorization, the worker key on X-TwinOS-Key."""

    def sent_headers(self):
        seen = {}

        class Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"{}"

        def fake_urlopen(req, timeout=None):
            seen.update({k.lower(): v for k, v in req.header_items()})
            return Resp()

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            w.Api().call("health/beat", {})
        return seen

    def test_anon_key_on_authorization_worker_key_on_its_own_header(self):
        with mock.patch.dict(os.environ, {"TWINOS_APIKEY": "eyJhbGciOiJIUzI1NiJ9.e30.anon"}):
            h = self.sent_headers()
        self.assertEqual(h["authorization"], "Bearer eyJhbGciOiJIUzI1NiJ9.e30.anon")
        self.assertEqual(h["x-twinos-key"], os.environ["TWINOS_WORKER_KEY"])

    def test_without_anon_key_the_worker_key_is_the_bearer(self):
        with mock.patch.dict(os.environ, {"TWINOS_APIKEY": ""}), \
             mock.patch("subprocess.run", side_effect=OSError):
            h = self.sent_headers()
        self.assertEqual(h["authorization"], "Bearer " + os.environ["TWINOS_WORKER_KEY"])


class TelechurnTests(unittest.TestCase):
    def test_csv_rows_posted(self):
        api = FakeApi()
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"HOME": d}):
            p = Path(d) / "EzyMap" / "telechurn" / "2026-10-05.csv"
            p.parent.mkdir(parents=True)
            with p.open("w", newline="") as f:
                wr = csv.writer(f)
                wr.writerow(["link_name", "joins", "leaves", "retained"])
                wr.writerow(["tt-live-2610", "12", "3", "9"])
            out = w.job_telechurn_import(api, {"week_start": "2026-10-05", "path": str(p)})
        self.assertEqual(out["rows"], 1)
        path, body, idem = api.calls[-1]
        self.assertEqual(path, "jobs/telechurn")
        self.assertEqual(body["rows"][0]["link_name"], "tt-live-2610")
        # A retried import must not run twice: one key for the week.
        self.assertTrue(idem and idem.startswith("telechurn:"))

    def test_the_same_week_gets_the_same_key_and_another_week_does_not(self):
        self.assertEqual(w._idem("telechurn", "2026-10-05"), w._idem("telechurn", "2026-10-05"))
        self.assertNotEqual(w._idem("telechurn", "2026-10-05"), w._idem("telechurn", "2026-10-12"))

    def test_the_post_carries_the_key_on_the_wire(self):
        # The retry loop inside Api.call re-sends the same request: without the
        # header the server cannot tell a retry from a second import.
        seen = {}

        class Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"{}"

        def fake_urlopen(req, timeout=None):
            seen.update({k.lower(): v for k, v in req.header_items()})
            return Resp()

        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"HOME": d}), \
                mock.patch("urllib.request.urlopen", fake_urlopen):
            p = Path(d) / "EzyMap" / "telechurn" / "2026-10-05.csv"
            p.parent.mkdir(parents=True)
            p.write_text("link_name,joins,leaves,retained\ntt-live-2610,12,3,9\n")
            w.job_telechurn_import(w.Api(), {"week_start": "2026-10-05", "path": str(p)})
        self.assertTrue(seen["idempotency-key"].startswith("telechurn:"), seen)


class RunOneTests(unittest.TestCase):
    def test_unknown_kind_reports_failure(self):
        api = FakeApi()
        w.run_one(api, {"id": "abc", "kind": "nope", "payload": {}})
        self.assertFalse(api.calls[-1][1]["ok"])

    def test_handler_exception_is_reported_not_raised(self):
        api = FakeApi()
        w.run_one(api, {"id": "abc", "kind": "research_batch", "payload": {}})
        self.assertFalse(api.calls[-1][1]["ok"])
        self.assertIn("Phase 5", api.calls[-1][1]["error"])


class DropFolderTests(unittest.TestCase):
    def test_oversize_refused(self):
        api = FakeApi()
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "big.mp4"
            p.write_bytes(b"0")
            with mock.patch.object(Path, "stat") as st:
                st.return_value.st_size = w.MAX_ASSET_BYTES + 1
                st.return_value.st_mtime = 0
                with self.assertRaises(RuntimeError):
                    w.signed_upload(api, p)

    def test_a_file_that_changed_after_the_size_was_read_is_refused(self):
        # The URL is signed for `size` bytes; sending a different file would
        # truncate or reject it silently. Fail before the PUT.
        api = FakeApi(status=200, body={"signed_url": "https://example.invalid/x", "path": "p"})
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "live.mp4"
            p.write_bytes(b"0")
            with mock.patch.object(Path, "read_bytes", return_value=b"0123456789"):
                with self.assertRaisesRegex(RuntimeError, "changed while uploading"):
                    w.signed_upload(api, p)


class LlmVariantsTests(unittest.TestCase):
    RAW = ["4590 held, bias up", "watch 4612"]

    def test_prompt_carries_the_raw_lines_and_the_json_rule(self):
        p = w.build_variants_prompt(self.RAW, ["telegram"], "en", angles=3)
        self.assertIn("4590 held", p)
        self.assertIn("JSON", p)
        self.assertIn("4590", p)  # the allowed numbers ride along
        self.assertIn("only", p.lower())

    def test_strict_json_round_trip(self):
        variants = w.parse_variants(
            '{"variants": [{"platform": "telegram", "angle": 1, "body": "a"},'
            ' {"platform": "telegram", "angle": 2, "body": "b"},'
            ' {"platform": "telegram", "angle": 3, "body": "c"}]}',
            ["telegram"], angles=3,
        )
        self.assertEqual([v["angle"] for v in variants], [1, 2, 3])

    def test_bad_shape_is_refused(self):
        for bad in ("not json", '{"variants": []}', '{"other": 1}',
                    '{"variants": [{"platform": "telegram", "angle": 1}]}'):
            with self.assertRaises(ValueError, msg=bad):
                w.parse_variants(bad, ["telegram"], angles=3)

    def test_only_a_loopback_model_is_called(self):
        for url in ("http://example.com:8080", "https://10.0.0.1/", "http://192.168.1.2:8080"):
            with self.assertRaises(RuntimeError, msg=url):
                w.job_llm_variants(FakeApi(), {"llama_url": url, "raw_lines": self.RAW})

    def test_handler_is_registered(self):
        self.assertIn("llm_variants", w.KINDS)
        self.assertIn("llm_variants", w.HANDLERS)


class RewriteTests(unittest.TestCase):
    BODY = "XAU holds 4590, bias up. Next I watch 4612."

    def _model(self, content, seen):
        doc = json.dumps({"choices": [{"message": {"content": content}}]}).encode()

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return doc

        def fake_urlopen(req, timeout=None):
            seen["prompt"] = json.loads(req.data.decode())["messages"][0]["content"]
            return Resp()

        return fake_urlopen

    def test_a_body_and_an_instruction_are_required(self):
        for payload in ({}, {"body": self.BODY}, {"instruction": "shorter"}):
            with self.assertRaises(RuntimeError, msg=payload):
                w.job_rewrite(FakeApi(), payload)

    def test_only_a_loopback_model_is_called(self):
        for url in ("http://example.com:8080", "https://10.0.0.1/"):
            with self.assertRaises(RuntimeError, msg=url):
                w.job_rewrite(FakeApi(), {"llama_url": url, "body": self.BODY, "instruction": "shorter"})

    def test_the_instruction_and_the_draft_numbers_ride_in_the_prompt(self):
        seen = {}
        with mock.patch("urllib.request.urlopen", self._model("softer text", seen)):
            out = w.job_rewrite(FakeApi(), {"llama_url": "http://127.0.0.1:8080", "body": self.BODY, "instruction": "shorter"})
        self.assertIn("shorter", seen["prompt"])
        self.assertIn("4590", seen["prompt"])           # the draft's own numbers come along
        self.assertIn("invent no price", seen["prompt"])
        self.assertEqual(out, {"body": "softer text"})

    def test_an_empty_answer_from_the_model_is_refused(self):
        seen = {}
        with mock.patch("urllib.request.urlopen", self._model("   ", seen)):
            with self.assertRaises(RuntimeError):
                w.job_rewrite(FakeApi(), {"llama_url": "http://127.0.0.1:8080", "body": self.BODY, "instruction": "shorter"})

    def test_handler_is_registered(self):
        self.assertIn("rewrite", w.KINDS)
        self.assertIn("rewrite", w.HANDLERS)


class LongformTests(unittest.TestCase):
    def test_longform_flag_cuts_the_best_window_with_chapters(self):
        from studio import longform

        home = Path(tempfile.mkdtemp())
        lives = home / "EzyMap" / "lives"
        lives.mkdir(parents=True)
        src = lives / "live_2026-09-28.mp4"
        src.write_bytes(b"x")
        with mock.patch.dict(os.environ, {"HOME": str(home)}), \
                mock.patch.object(longform, "run_long", return_value={"long_form": "long.mp4", "chapters": 4}) as run:
            out = w.job_clip(FakeApi(), {"path": str(src), "longform": True, "lang": "en"})
        self.assertEqual(out, {"long_form": "long.mp4", "chapters": 4})
        run.assert_called_once_with(src, lang="en")

    def test_without_the_flag_clips_still_go_through_clipper(self):
        from studio import clipper

        home = Path(tempfile.mkdtemp())
        lives = home / "EzyMap" / "lives"
        lives.mkdir(parents=True)
        src = lives / "live_2026-09-28.mp4"
        src.write_bytes(b"x")
        with mock.patch.dict(os.environ, {"HOME": str(home)}), \
                mock.patch.object(clipper, "run", return_value={"clips": []}) as run:
            out = w.job_clip(FakeApi(), {"path": str(src), "max_clips": 1})
        self.assertEqual(out, {"clips": []})
        run.assert_called_once()


class ClipCandidatesTests(unittest.TestCase):
    """The scan ranks moments and draws one cover for the top one."""

    MOMENT = {"start": 70.0, "end": 100.0, "score": 3.0, "reason": "burst: entry, risk",
              "text": "gold held 4600 and the entry was clean"}

    def run_scan(self, fake_run):
        from studio import moments

        home = Path(tempfile.mkdtemp())
        lives = home / "EzyMap" / "lives"
        lives.mkdir(parents=True)
        src = lives / "live_2026-09-28.mp4"
        src.write_bytes(b"x")
        with mock.patch.dict(os.environ, {"HOME": str(home)}), \
                mock.patch.object(moments, "find_moments", return_value=[dict(self.MOMENT)]), \
                mock.patch.object(w.shutil, "which", return_value="/usr/bin/ffmpeg"), \
                mock.patch.object(w.subprocess, "run", side_effect=fake_run):
            return w.job_clip_candidates(FakeApi(), {"path": str(src)})

    def test_the_cover_is_drawn_from_the_top_moment_with_its_words(self):
        calls = []
        out = self.run_scan(lambda cmd, **kw: calls.append(cmd))
        self.assertEqual(out["cover"]["file"], "live_2026-09-28_70.jpg")
        self.assertEqual(out["candidates"][0]["start_s"], 70.0)
        self.assertIn("drawtext", " ".join(calls[0]))
        self.assertIn("gold held 4600", " ".join(calls[0]))

    def test_a_cover_failure_does_not_fail_the_scan(self):
        def boom(cmd, **kw):
            raise subprocess.CalledProcessError(1, cmd)

        out = self.run_scan(boom)
        self.assertNotIn("cover", out)
        self.assertEqual(len(out["candidates"]), 1)


class CheckMediaPath(unittest.TestCase):
    """Job payloads may name files only inside the EzyMap tree."""

    def test_a_path_under_ezymap_passes(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"HOME": d}):
            p = Path(d) / "EzyMap" / "lives" / "rec.mp4"
            p.parent.mkdir(parents=True)
            p.write_bytes(b"x")
            self.assertEqual(w.check_media_path(p, "clip"), p.resolve())

    def test_a_path_outside_is_refused(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"HOME": d}):
            p = Path(d) / "secret.txt"
            p.write_text("x")
            with self.assertRaisesRegex(RuntimeError, "outside the EzyMap tree"):
                w.check_media_path(p, "clip")

    def test_a_dotdot_escape_is_refused_after_resolving(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"HOME": d}):
            p = Path(d) / "EzyMap" / "lives" / ".." / ".." / "etc" / "passwd"
            with self.assertRaisesRegex(RuntimeError, "outside the EzyMap tree"):
                w.check_media_path(p, "clip_candidates")


class ContentTypeFor(unittest.TestCase):
    def test_images_get_their_own_type(self):
        self.assertEqual(w.content_type_for(Path("a.jpg")), "image/jpeg")
        self.assertEqual(w.content_type_for(Path("a.jpeg")), "image/jpeg")
        self.assertEqual(w.content_type_for(Path("a.webp")), "image/webp")
        self.assertEqual(w.content_type_for(Path("a.PNG")), "image/png")

    def test_video_and_unknown(self):
        self.assertEqual(w.content_type_for(Path("a.mp4")), "video/mp4")
        self.assertEqual(w.content_type_for(Path("a.weird")), "application/octet-stream")

    def test_every_drop_folder_video_type_has_its_own_mime(self):
        # A .mov uploaded as video/mp4 is refused or mistranscoded downstream.
        self.assertEqual(w.content_type_for(Path("a.MOV")), "video/quicktime")
        self.assertEqual(w.content_type_for(Path("a.webm")), "video/webm")


class BackupTests(unittest.TestCase):
    """The dump is owner-only from creation and the password never rides on argv."""

    URL = "postgresql://postgres:pa%40ss@db.host:5432/postgres"

    def run_backup(self, which, fake_run):
        def which_of(name):
            return "/usr/bin/" + name if name in which else None
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(w, "BACKUP_DIR", Path(d)), \
                mock.patch.object(w, "keyring", return_value=self.URL), \
                mock.patch.object(w.shutil, "which", side_effect=which_of), \
                mock.patch.object(w.subprocess, "run", side_effect=fake_run):
            return w.job_backup(FakeApi(), {})

    def test_without_pg_dump_the_argv_fallback_is_refused_unless_opted_in(self):
        calls = []
        with mock.patch.dict(os.environ, {"TWINOS_ALLOW_DB_URL_ARGV": ""}):
            with self.assertRaisesRegex(RuntimeError, "postgresql-client") as cm:
                self.run_backup({"supabase"}, lambda cmd, **kw: calls.append(cmd))
        self.assertIn("TWINOS_ALLOW_DB_URL_ARGV", str(cm.exception))
        self.assertEqual(calls, [])  # the dump never ran

    def test_pg_dump_gets_the_password_in_env_never_in_argv(self):
        from types import SimpleNamespace

        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"], seen["env"] = cmd, kw.get("env") or {}
            return SimpleNamespace(returncode=1, stdout="", stderr="boom")

        with self.assertRaisesRegex(RuntimeError, "dump failed"):
            self.run_backup({"pg_dump"}, fake_run)
        self.assertNotIn("pa@ss", " ".join(seen["cmd"]))
        self.assertNotIn("pa%40ss", " ".join(seen["cmd"]))
        self.assertEqual(seen["env"]["PGPASSWORD"], "pa@ss")

    def test_the_whole_dump_runs_under_a_restrictive_umask_and_restores_it(self):
        before = os.umask(0o077)
        os.umask(before)  # read the current mask without changing it
        seen = {}

        def fake_run_backup():
            current = os.umask(0o022)
            os.umask(current)
            seen["mask"] = current
            return {"file": "x"}

        with mock.patch.object(w, "_run_backup", fake_run_backup):
            self.assertEqual(w.job_backup(FakeApi(), {}), {"file": "x"})
        after = os.umask(before)  # restore, and read what it was
        self.assertEqual(seen["mask"], 0o077)
        self.assertEqual(after, before)


class PgEnvFromUrl(unittest.TestCase):
    def test_the_password_lands_in_the_env_never_in_a_command_argument(self):
        env, dbname = w._pg_env_from_url("postgresql://postgres:secret@db.host:5432/postgres")
        self.assertEqual(dbname, "postgres")
        self.assertEqual(env["PGPASSWORD"], "secret")
        self.assertEqual(env["PGHOST"], "db.host")
        self.assertEqual(env["PGPORT"], "5432")
        self.assertEqual(env["PGUSER"], "postgres")

    def test_a_percent_encoded_password_is_decoded(self):
        # libpq sends PGPASSWORD verbatim; it never decodes it the way it
        # decodes a full connection URI. A password holding a reserved
        # character is percent-encoded in the DSN, so passing the encoded
        # text through authenticates as the wrong password. Three nightly
        # backups failed on exactly this before the unquote.
        for raw, encoded in (("Zarul@24071994", "Zarul%4024071994"),
                             ("pa:ss", "pa%3Ass"),
                             ("pa/ss", "pa%2Fss"),
                             ("pa ss", "pa%20ss")):
            env, _ = w._pg_env_from_url(f"postgresql://u:{encoded}@db.host:5432/postgres")
            self.assertEqual(env["PGPASSWORD"], raw, encoded)

    def test_an_encoded_username_is_decoded_too(self):
        env, _ = w._pg_env_from_url("postgresql://user%40name:pw@db.host:5432/postgres")
        self.assertEqual(env["PGUSER"], "user@name")

    def test_a_url_without_a_database_name_is_refused(self):
        with self.assertRaises(RuntimeError):
            w._pg_env_from_url("postgresql://postgres:secret@db.host")

    def test_a_non_postgres_url_is_refused(self):
        with self.assertRaises(RuntimeError):
            w._pg_env_from_url("mysql://x/y")


if __name__ == "__main__":
    unittest.main()
