"""Tests for skills/_lib/chief_handover.py: the handover distill and what a session start is handed.

Run:  python -m unittest discover -s tests -v

The model is a fake that answers with the four sections; the clock is passed in and
the log's mtime is set against it, so nothing here waits or depends on load.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "skills" / "_lib"))

import chief_handover as ch  # noqa: E402

NOW = 1_800_000_000.0


def reply(note: str = "app#1 building") -> str:
    return "".join(f"{name}\n- {note if name == ch.SECTIONS[0] else 'None.'}\n\n" for name in ch.SECTIONS)


class Model:
    """Records every prompt and answers with a numbered current state."""

    def __init__(self, answer=None, during=None) -> None:
        self.prompts: list = []
        self.answer = answer
        self.during = during

    def __call__(self, prompt: str, model: str, cwd: Path) -> str:
        self.prompts.append(prompt)
        if self.during:
            self.during()
        return self.answer if self.answer is not None else reply(f"state {len(self.prompts)}")


class HandoverCase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.state = Path(self._td.name).resolve()
        env = mock.patch.dict(os.environ, {"COPILOT_HOOKS_STATE_DIR": str(self.state)})
        env.start()
        self.addCleanup(env.stop)
        self.log = self.state / ch.LOG_FILENAME

    def write_log(self, data: bytes, age: float = 3600) -> None:
        self.log.write_bytes(data)
        os.utime(self.log, (NOW - age, NOW - age))

    def append(self, data: bytes, age: float = 3600) -> None:
        self.write_log(self.log.read_bytes() + data, age)

    def distill(self, model: Model = None, **kwargs):
        return ch.distill(self.state, now=NOW, ask=model or Model(), **kwargs)

    def written(self) -> list:
        return sorted(p.relative_to(self.state).as_posix() for p in self.state.rglob("*") if p.is_file())

    def archives(self) -> list:
        return sorted((self.state / ch.ARCHIVE_DIRNAME).iterdir())


class DistillTests(HandoverCase):
    def test_the_archive_is_the_snapshot_byte_for_byte_and_the_log_is_untouched(self) -> None:
        # CRLF, a multi-byte character and a byte that is not UTF-8: none may be rewritten.
        data = "checkpoint é\r\nlane app#1\r\n".encode("utf-8") + b"\xff tail\n"
        self.write_log(data)
        before = self.log.stat().st_mtime_ns
        code, line = self.distill()
        self.assertEqual((code, line.split()[0]), (0, "HANDOVER_DISTILL=done"))
        [archive] = self.archives()
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), hashlib.sha256(data).hexdigest())
        self.assertEqual(self.log.read_bytes(), data)
        self.assertEqual(self.log.stat().st_mtime_ns, before)
        side = json.loads((self.state / ch.SIDECAR_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual((side["offset"], side["archive"]), (len(data), f"{ch.ARCHIVE_DIRNAME}/{archive.name}"))

    def test_the_current_state_has_the_four_sections_under_the_live_data_note(self) -> None:
        self.write_log(b"lane app#1\n")
        self.distill(Model(answer="Here it is:\n```markdown\n" + reply() + "```"))
        text = (self.state / ch.CURRENT_FILENAME).read_text(encoding="utf-8")
        self.assertIn("Live Board and GitLab data win", text.split(ch.SECTIONS[0])[0])
        at = [text.index(name) for name in ch.SECTIONS]
        self.assertEqual(at, sorted(at))
        self.assertNotIn("```", text)
        self.assertNotIn("Here it is", text)

    def test_a_second_run_reads_only_what_was_appended_and_keeps_the_first_archive(self) -> None:
        self.write_log(b"old checkpoint ALPHA\n")
        self.distill()
        first = self.archives()[0].read_bytes()
        model = Model()
        self.assertEqual(self.distill(model)[1].split("=")[1].split()[0], "nothing")
        self.assertEqual(model.prompts, [])
        self.append(b"new checkpoint BRAVO\n")
        self.assertEqual(self.distill(model)[0], 0)
        self.assertIn("BRAVO", model.prompts[0])
        self.assertNotIn("ALPHA", model.prompts[0])
        self.assertIn("- state 1", model.prompts[0])
        self.assertEqual([a.read_bytes() for a in self.archives()].count(first), 1)
        self.assertEqual(len(self.archives()), 2)
        full = Model()
        self.distill(full, full=True)
        self.assertIn("ALPHA", full.prompts[0])

    def test_a_long_log_is_folded_in_over_several_calls_with_none_of_it_dropped(self) -> None:
        self.write_log(b"A" * 25 + b"B" * 25 + b"C" * 10)
        model = Model()
        with mock.patch.object(ch, "CHUNK_CHARS", 25):
            code, line = self.distill(model)
        self.assertEqual((code, "calls=3" in line), (0, True))
        for chunk, prompt in zip(("A" * 25, "B" * 25, "C" * 10), model.prompts):
            self.assertIn(chunk, prompt)
        self.assertIn("- state 2", model.prompts[2])

    def test_a_rewritten_log_keeps_the_published_state_in_the_models_input(self) -> None:
        self.write_log(b"first\n")
        self.distill()
        self.write_log(b"rewritten from scratch\n")
        model = Model()
        self.distill(model)
        self.assertIn("- state 1", model.prompts[0])
        self.assertIn("rewritten from scratch", model.prompts[0])

    def test_an_incomplete_reply_publishes_nothing(self) -> None:
        self.write_log(b"lane app#1\n")
        for answer in ("", "## In-flight lanes\n- x\n", reply() + "x" * 20000,
                       "\n".join(reversed(ch.SECTIONS))):
            code, line = self.distill(Model(answer=answer))
            self.assertEqual((code, line.startswith("HANDOVER_DISTILL=failed")), (1, True), line)
        self.assertFalse((self.state / ch.CURRENT_FILENAME).exists())
        self.assertFalse((self.state / ch.SIDECAR_FILENAME).exists())
        self.assertEqual(self.log.read_bytes(), b"lane app#1\n")

    def test_a_reader_never_sees_a_partial_current_state(self) -> None:
        self.write_log(b"one\n")
        self.distill()
        current = self.state / ch.CURRENT_FILENAME
        published = current.read_bytes()
        self.append(b"two\n")
        with mock.patch("fleet_core.hooks_state.os.replace", side_effect=OSError("disk full")):
            code, line = self.distill()
        self.assertEqual(code, 1, line)
        self.assertEqual(current.read_bytes(), published)
        self.assertEqual(list(self.state.glob(".chief-handover-current*.tmp")), [])

    def test_a_sidecar_that_fails_to_land_repeats_text_and_loses_none(self) -> None:
        self.write_log(b"one ALPHA\n")
        self.distill()
        self.append(b"two BRAVO\n")
        real = ch.atomic_write_text

        def fail_sidecar(path, *args, **kwargs):
            if path.name == ch.SIDECAR_FILENAME:
                raise PermissionError("held open")
            real(path, *args, **kwargs)

        with mock.patch.object(ch, "atomic_write_text", side_effect=fail_sidecar):
            self.assertEqual(self.distill()[0], 1)
        text = ch.injection(self.state, 24000)
        self.assertIn("two BRAVO", text)
        self.assertIn("Distilled", text)

    def test_a_publish_that_landed_during_the_model_call_is_not_overwritten(self) -> None:
        self.write_log(b"one\n")
        other = {"version": 1, "offset": 0, "sha256": "x", "archive": "a", "distilled_at": "t"}
        model = Model(during=lambda: (self.state / ch.SIDECAR_FILENAME).write_text(json.dumps(other), "utf-8"))
        code, line = self.distill(model)
        self.assertEqual(code, ch.SKIPPED_EXIT, line)
        self.assertFalse((self.state / ch.CURRENT_FILENAME).exists())

    def test_nothing_is_written_outside_the_state_folder_or_inside_the_checkout(self) -> None:
        self.write_log(b"one\n")
        self.distill()
        [archive] = self.archives()
        self.assertEqual(self.written(), sorted([ch.LOG_FILENAME, ch.CURRENT_FILENAME, ch.SIDECAR_FILENAME,
                                                 f"{ch.ARCHIVE_DIRNAME}/{archive.name}"]))
        inside = ch.LITE_ROOT / "copilot" / "state-for-test"
        code, line = ch.distill(inside, now=NOW, ask=Model())
        self.assertEqual((code, "inside the checkout" in line), (1, True))
        self.assertFalse(inside.exists())

    def test_a_current_state_that_cannot_be_read_is_not_written_over(self) -> None:
        self.write_log(b"one\n")
        current = self.state / ch.CURRENT_FILENAME
        current.write_bytes(b"\xff\xfe broken")
        model = Model()
        code, line = self.distill(model)
        self.assertEqual((code, line.startswith("HANDOVER_DISTILL=failed")), (1, True), line)
        self.assertEqual((current.read_bytes(), model.prompts), (b"\xff\xfe broken", []))

    def test_no_log_is_nothing_to_do(self) -> None:
        self.assertEqual(self.distill(), (0, "HANDOVER_DISTILL=nothing reason=no handover log yet"))
        self.assertEqual(self.written(), [])


class BusyTests(HandoverCase):
    def assert_skipped(self, why: str) -> None:
        model = Model()
        code, line = self.distill(model)
        self.assertEqual(code, ch.SKIPPED_EXIT, line)
        self.assertIn(why, line)
        self.assertEqual(model.prompts, [])
        self.assertFalse((self.state / ch.ARCHIVE_DIRNAME).exists())
        self.assertFalse((self.state / ch.CURRENT_FILENAME).exists())

    def plan(self, **doc) -> None:
        (self.state / "chief-plan.json").write_text(json.dumps(doc), encoding="utf-8")

    def marker(self, pid: int, label: str = "gate") -> None:
        folder = self.state / "gate-inflight"
        folder.mkdir(exist_ok=True)
        (folder / f"{pid}.json").write_text(json.dumps({"pid": pid, "repo": "E:/stubfolder/app", "label": label}),
                                            encoding="utf-8")

    def test_a_fresh_log_write_skips(self) -> None:
        self.write_log(b"mid-checkpoint\n", age=30)
        self.assert_skipped("skipped: chief busy (the handover log was written 30 s ago)")

    def test_a_lane_or_queue_row_at_gate_skips(self) -> None:
        self.write_log(b"x\n")
        self.plan(lanes=[{"repo": "app", "status": "gate"}], queue=[])
        self.assert_skipped("chief busy (a lane is at gate: app)")
        self.plan(lanes=[], queue=[{"repo": "web", "status": "gate"}])
        self.assert_skipped("chief busy (a lane is at gate: web)")

    def test_a_running_gate_or_merge_skips(self) -> None:
        self.write_log(b"x\n")
        self.marker(os.getpid(), "a merge")
        self.assert_skipped("chief busy (a merge is running in app)")

    def test_a_state_that_cannot_be_read_is_unknown_not_idle(self) -> None:
        self.write_log(b"x\n")
        (self.state / "chief-plan.json").write_text("{half", encoding="utf-8")
        self.assert_skipped("skipped: chief state unknown (plan")
        self.plan(lanes=[], queue=[])
        folder = self.state / "gate-inflight"
        folder.mkdir()
        (folder / "1.json").write_text("{half", encoding="utf-8")
        self.assert_skipped("chief state unknown (gate markers")

    def test_it_runs_when_the_log_is_quiet_and_no_gate_is_live(self) -> None:
        self.write_log(b"x\n", age=ch.QUIET_SECONDS + 1)
        self.plan(lanes=[{"repo": "app", "status": "building"}], queue=[{"repo": "app", "status": "queued"}])
        finished = subprocess.Popen([sys.executable, "-c", ""], creationflags=ch.NO_WINDOW)
        finished.wait(timeout=60)
        self.marker(finished.pid)
        code, line = self.distill()
        self.assertEqual(code, 0, line)


class InjectionTests(HandoverCase):
    def distilled(self) -> None:
        self.write_log(b"old checkpoint ALPHA\n")
        self.distill()

    def test_the_current_state_and_what_was_appended_since(self) -> None:
        self.distilled()
        quiet = ch.injection(self.state, 24000)
        self.assertIn("(nothing)", quiet)
        self.append(b"new checkpoint BRAVO\r\n")
        text = ch.injection(self.state, 24000)
        self.assertTrue(text.startswith(f"Your handover, from {ch.CURRENT_FILENAME} (distilled "))
        self.assertIn("- state 1", text)
        self.assertIn("new checkpoint BRAVO", text)
        self.assertNotIn("ALPHA", text)
        self.assertIn(ch.ARCHIVE_DIRNAME, text)

    def test_a_long_tail_keeps_the_newest_inside_the_bound_and_says_what_is_missing(self) -> None:
        self.distilled()
        self.append(b"EARLY " + b"y" * 50000 + b" NEWEST")
        text = ch.injection(self.state, 24000)
        self.assertLess(len(text), 24000 + 800)
        self.assertIn("NEWEST", text)
        self.assertNotIn("EARLY", text)
        self.assertIn("appended before these are not shown", text)

    def fallback(self, why: str) -> str:
        text = ch.injection(self.state, 24000)
        self.assertTrue(text.startswith(f"Your handover log ({ch.LOG_FILENAME}), as you last wrote it."), text[:200])
        self.assertIn(why, text)
        self.assertTrue(text.endswith(ch._decode(self.log.read_bytes())[-24000:]))
        return text

    def test_a_log_never_distilled_falls_back_to_its_last_characters(self) -> None:
        self.write_log(b"HEAD " + b"z" * 30000 + b" TAIL")
        self.assertNotIn("HEAD", self.fallback("No distilled current state yet."))

    def test_a_missing_current_state_falls_back_and_says_so(self) -> None:
        self.distilled()
        (self.state / ch.CURRENT_FILENAME).unlink()
        self.fallback(f"unknown: {ch.CURRENT_FILENAME} missing or unreadable")

    def test_a_bad_or_unreadable_sidecar_falls_back_as_unknown(self) -> None:
        self.distilled()
        side = self.state / ch.SIDECAR_FILENAME
        for junk in ("{half", "[]", json.dumps({"version": 9, "offset": 0, "sha256": "", "archive": "",
                                                  "distilled_at": ""})):
            side.write_text(junk, encoding="utf-8")
            self.fallback(f"unknown: {ch.SIDECAR_FILENAME} unreadable")
        side.unlink()
        side.mkdir()  # a read that raises OSError
        self.fallback(f"unknown: {ch.SIDECAR_FILENAME} unreadable")

    def test_a_log_rewritten_since_the_snapshot_falls_back(self) -> None:
        self.distilled()
        self.write_log(b"new checkpoint, the old text edited away, long enough to pass the offset\n")
        self.fallback("the log was rewritten since that snapshot")

    def test_a_missing_log_says_where_to_start_one(self) -> None:
        self.assertIn("No handover log yet", ch.injection(self.state, 24000))


class ModelCallTests(unittest.TestCase):
    def test_the_prompt_goes_over_stdin_with_every_tool_off_and_no_session_id(self) -> None:
        done = subprocess.CompletedProcess([], 0, stdout="ok", stderr="")
        with mock.patch.dict(os.environ, {"APP_LAUNCHER_SESSION_ID": "chief-1", "COPILOT_ALLOW_ALL": "true"}), \
                mock.patch.object(ch.shutil, "which", return_value="copilot"), \
                mock.patch.object(ch.subprocess, "run", return_value=done) as run:
            self.assertEqual(ch.ask_copilot("the prompt", "some-model", Path(".")), "ok")
        argv, kwargs = run.call_args.args[0], run.call_args.kwargs
        self.assertIn("--available-tools=", argv)
        self.assertEqual(argv[-2:], ["--model", "some-model"])
        self.assertNotIn("the prompt", argv)
        self.assertEqual(kwargs["input"], "the prompt")
        self.assertNotIn("APP_LAUNCHER_SESSION_ID", kwargs["env"])
        self.assertNotIn("COPILOT_ALLOW_ALL", kwargs["env"])

    def test_a_run_with_no_model_still_passes_one(self) -> None:
        done = subprocess.CompletedProcess([], 0, stdout="ok", stderr="")
        with tempfile.TemporaryDirectory() as td:
            config = Path(td) / "webapp_config.json"
            config.write_text(json.dumps({"copilot_model": "gpt-6-luna"}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"LAUNCHER_WEBAPP_CONFIG": str(config)}), \
                    mock.patch.object(ch.shutil, "which", return_value="copilot"), \
                    mock.patch.object(ch.subprocess, "run", return_value=done) as run:
                ch.ask_copilot("p", "", Path("."))
        self.assertEqual(run.call_args.args[0][-2:], ["--model", "gpt-6-luna"])

    def test_a_failed_or_absent_copilot_is_an_error_not_an_empty_state(self) -> None:
        with mock.patch.object(ch.shutil, "which", return_value=None):
            with self.assertRaises(ch.DistillError):
                ch.ask_copilot("p", "", Path("."))
        failed = subprocess.CompletedProcess([], 1, stdout="", stderr="not signed in\n")
        with mock.patch.object(ch.shutil, "which", return_value="copilot"), \
                mock.patch.object(ch.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(ch.DistillError, "not signed in"):
                ch.ask_copilot("p", "", Path("."))

    def test_the_verb_is_mounted(self) -> None:
        parser = argparse.ArgumentParser()
        ch.add_parser(parser.add_subparsers(dest="cmd"))
        args = parser.parse_args(["handover-distill", "--full"])
        self.assertIs(args.func, ch.cmd_distill)
        self.assertEqual((args.model, args.full), ("", True))


class AppendTests(HandoverCase):
    def append_text(self, text: str = "checkpoint: app#1 building"):
        return ch.append(self.state, text, now=NOW)

    def test_it_only_appends_and_earlier_bytes_are_unchanged(self) -> None:
        earlier = "first checkpoint \u00e9\r\nno trailing newline".encode("utf-8")
        self.write_log(earlier)
        code, line = self.append_text("second")
        self.assertEqual(code, 0, line)
        data = self.log.read_bytes()
        self.assertEqual(data[:len(earlier)], earlier)
        self.assertIn(b"second", data[len(earlier):])
        self.assertEqual(line, f"HANDOVER_APPENDED={len(data) - len(earlier)}")
        before = data
        self.append_text("third")
        self.assertEqual(self.log.read_bytes()[:len(before)], before)

    def test_each_block_is_timestamped_and_a_missing_log_is_started(self) -> None:
        self.assertEqual(self.append_text("one")[0], 0)
        text = self.log.read_text(encoding="utf-8")
        self.assertIn("2027-01-15T08:00:00Z", text)
        self.assertTrue(text.rstrip().endswith("one"))
        self.assertEqual(self.written(), [ch.LOG_FILENAME])

    def test_an_append_leaves_the_distilled_offset_valid(self) -> None:
        self.write_log(b"one\n")
        self.distill()
        self.assertEqual(ch.append(self.state, "two")[0], 0)
        self.assertIsNotNone(ch.read_current(self.state).offset)

    def test_an_empty_text_or_a_state_folder_inside_the_checkout_is_refused(self) -> None:
        self.write_log(b"one\n")
        code, line = self.append_text("   \n")
        self.assertEqual((code, line.startswith("HANDOVER_APPEND=failed reason=")), (1, True))
        self.assertEqual(self.log.read_bytes(), b"one\n")
        inside = ch.LITE_ROOT / "copilot" / "state-for-test"
        code, line = ch.append(inside, "x", now=NOW)
        self.assertEqual((code, "inside the checkout" in line), (1, True))
        self.assertFalse(inside.exists())

    def test_the_verb_takes_text_or_a_file_and_prints_its_own_error(self) -> None:
        import chief_ops
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(chief_ops.main(["handover", "append", "from argv"]), 0)
            note = self.state / "note.txt"
            note.write_text("from file", encoding="utf-8")
            self.assertEqual(chief_ops.main(["handover", "append", "--file", str(note)]), 0)
            self.assertEqual(chief_ops.main(["handover", "append", "--file", str(self.state / "none.txt")]), 1)
        text = self.log.read_text(encoding="utf-8")
        self.assertTrue("from argv" in text and "from file" in text)
        lines = out.getvalue().splitlines()
        self.assertTrue(lines[0].startswith("HANDOVER_APPENDED=") and lines[1].startswith("HANDOVER_APPENDED="))
        self.assertTrue(lines[2].startswith("HANDOVER_APPEND=failed reason="), lines)

    def test_the_distill_says_it_does_not_refresh_the_log(self) -> None:
        self.write_log(b"one\n")
        code, line = self.distill()
        self.assertIn("handover append", line)


if __name__ == "__main__":
    unittest.main()
