"""SB-16: shared Drive blackboard lane against temporary folders.

Every lane here is pointed at inbox/outbox folders inside a
TemporaryDirectory, so no real Drive folder is touched and nothing
here talks to Google or the network; the constructor never creates
folders, so even the registry test stays read-only.
"""

import dataclasses
import re
import tempfile
import unittest
from pathlib import Path

from switchboard.lanes import registry
from switchboard.lanes.base import LaneError
from switchboard.lanes.blackboard import (
    FIELDS,
    FROM,
    BlackboardLane,
    external_id_for,
)

_FIELD_LINE = re.compile(r"^[A-Za-z][A-Za-z0-9 ]*: ")


class BlackboardFixture(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.root = Path(base.name)
        self.inbox = self.root / "inbox"
        self.outbox = self.root / "outbox"
        self.inbox.mkdir()
        self.outbox.mkdir()

    def lane(self, **kwargs):
        kwargs.setdefault("id", "tokenator")
        kwargs.setdefault("name", "Tokenator")
        kwargs.setdefault("inbox", self.inbox)
        kwargs.setdefault("outbox", self.outbox)
        kwargs.setdefault("target", "Tokenator")
        return BlackboardLane(**kwargs)

    def dispatch(self, client_id="call-1-task-1", **fields):
        task = {"client_id": client_id, "title": "tidy the shed",
                "prompt": "Tidy the shed and report what changed."} | fields
        return self.lane().dispatch(task)

    def note_names(self):
        return sorted(path.name for path in self.outbox.glob("*"))

    def note_text(self, external_id):
        return (self.outbox / f"{external_id}.md").read_text(encoding="utf-8")

    def write_reply(self, external_id, status="done", reply="Done.", **fields):
        payload = {"status": status, "Task": external_id, "Reply": reply} | fields
        path = self.inbox / f"{external_id}.md"
        path.write_text(
            "\n".join(f"{key}: {value}" for key, value in payload.items()) + "\n",
            encoding="utf-8")
        return path


class NoteFormatTest(BlackboardFixture):
    def test_note_has_status_line_six_fields_and_change_log(self):
        external_id = self.dispatch()
        self.assertEqual(external_id, external_id_for("call-1-task-1"))
        self.assertEqual(self.note_names(), [f"{external_id}.md"])
        text = self.note_text(external_id)
        lines = text.splitlines()
        self.assertEqual(lines[0], "status: open")
        # Exactly the six fields, and no others.
        field_lines = [line for line in lines[1:] if _FIELD_LINE.match(line)]
        self.assertEqual([line.split(":")[0] for line in field_lines], list(FIELDS))
        values = dict(line.split(": ", 1) for line in field_lines)
        self.assertEqual(values["Task"], "tidy the shed")
        self.assertEqual(values["From"], FROM)
        self.assertEqual(values["To"], "Tokenator")
        self.assertEqual(values["Ask"], "Tidy the shed and report what changed.")
        self.assertEqual(values["Context"], "")
        self.assertEqual(values["Reply"], "")
        # A change log with the creation entry.
        self.assertIn("## Change log", lines)
        entries = [line for line in lines if line.startswith("- ")]
        self.assertEqual(len(entries), 1)
        self.assertIn("created", entries[0])


class ManyLinesTest(BlackboardFixture):
    ASK = "Tidy the shed.\nFrom: the left\nReply: by noon\n## Change log\n- keep one"

    def test_ask_of_many_lines_keeps_six_fields_and_survives_a_cancel(self):
        external_id = self.dispatch(prompt=self.ASK)
        text = self.note_text(external_id)
        fields = [line.split(":")[0] for line in text.splitlines()[1:]
                  if _FIELD_LINE.match(line)]
        self.assertEqual(fields, list(FIELDS))
        self.assertTrue(self.lane().cancel(external_id))
        after = self.note_text(external_id)
        for line in self.ASK.splitlines():
            self.assertIn(line, after)
        self.assertEqual(after.splitlines()[0], "status: cancelled")

    def test_whole_reply_is_reported_and_an_edit_to_any_line_counts(self):
        external_id = self.dispatch()
        lane = self.lane()
        self.write_reply(external_id, reply="Done.\nNote: moved the bike.\nTo: do next")
        first = lane.poll(external_id)
        self.assertIn("moved the bike", first[0].summary)
        self.assertIn("do next", first[0].summary)
        self.write_reply(external_id, reply="Done.\nNote: sold the bike.\nTo: do next")
        second = lane.poll(external_id)
        self.assertIn("sold the bike", second[0].summary)
        self.assertNotEqual(first[0].key, second[0].key)

    def test_reply_without_a_reply_field_still_counts(self):
        for client, gap in (("gap", "\n\n"), ("no-gap", "\n")):
            external_id = self.dispatch(client_id=client)
            (self.inbox / f"{external_id}.md").write_text(
                f"status: done\nTask: the shed{gap}I finished it.\n")
            event = self.lane().poll(external_id)[0]
            self.assertEqual(event.kind, "completion")
            self.assertIn("for the shed: I finished it.", event.summary)

    def test_reply_may_mention_a_change_log(self):
        external_id = self.dispatch()
        self.write_reply(external_id, reply="Updated the\nchange log\nand the shed.")
        self.assertIn("and the shed", self.lane().poll(external_id)[0].summary)

    def test_a_very_long_reply_says_there_is_more(self):
        external_id = self.dispatch()
        self.write_reply(external_id, reply="All good. " * 300)
        self.assertIn("There is more in the note", self.lane().poll(external_id)[0].summary)

    def test_reported_reply_is_not_followed_by_still_waiting(self):
        external_id = self.dispatch()
        lane = self.lane()
        self.write_reply(external_id, status="unclear", reply="Which shed?")
        for _ in range(2):
            self.assertEqual([event.kind for event in lane.poll(external_id)],
                             ["question"])


class RedactionRefusalTest(BlackboardFixture):
    def test_secret_bearing_text_is_refused_and_no_file_is_created(self):
        for bad in ("use api_key=supersecretvalue123 when you run",
                    "the deploy token is ghp_" + "a" * 24,
                    "connect with password is hunter2"):
            with self.subTest(bad=bad[:24]):
                with self.assertRaises(LaneError):
                    self.dispatch(client_id="refused", prompt=bad)
        self.assertEqual(self.note_names(), [])

    def test_safe_text_still_dispatches_after_refusals(self):
        with self.assertRaises(LaneError):
            self.dispatch(client_id="refused", prompt="api_key=nope1234567890abcdef")
        external_id = self.dispatch(client_id="safe")
        self.assertIn(f"{external_id}.md", self.note_names())


class ReplyReportedOnceTest(BlackboardFixture):
    def test_reply_keeps_its_key_if_the_file_is_saved_again(self):
        external_id = self.dispatch()
        lane = self.lane()
        path = self.write_reply(external_id)
        first = lane.poll(external_id)
        self.assertEqual([event.kind for event in first], ["completion"])
        key = first[0].key
        # Saved again with the same content: the same key, stored once.
        path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        second = lane.poll(external_id)
        self.assertEqual([event.key for event in second], [key])
        # A fresh lane (restart) yields the same stable key, so core's
        # key dedupe drops the repeat.
        fresh = self.lane().poll(external_id)
        self.assertEqual([event.key for event in fresh], [key])

    def test_a_genuine_content_edit_is_a_new_happening(self):
        external_id = self.dispatch()
        lane = self.lane()
        self.write_reply(external_id, reply="Half done.")
        first = lane.poll(external_id)
        path = self.write_reply(external_id, reply="Now finished.")
        second = lane.poll(external_id)
        self.assertEqual([event.kind for event in second], ["completion"])
        self.assertNotEqual(first[0].key, second[0].key)
        self.assertEqual(path.stem, external_id)


class StatusMappingTest(BlackboardFixture):
    def poll_one(self, external_id):
        events = self.lane().poll(external_id)
        self.assertEqual(len(events), 1)
        return events[0]

    def test_failed_maps_to_failure_and_unclear_to_question(self):
        external_id = self.dispatch()
        self.write_reply(external_id, status="failed", reply="The shed is stuck.")
        event = self.poll_one(external_id)
        self.assertEqual(event.kind, "failure")
        external_id = self.dispatch(client_id="task-2")
        self.write_reply(external_id, status="unclear", reply="Maybe?")
        event = self.poll_one(external_id)
        self.assertEqual(event.kind, "question")

    def test_done_without_a_reply_is_never_a_completion(self):
        external_id = self.dispatch()
        self.write_reply(external_id, status="done", reply="")
        event = self.poll_one(external_id)
        self.assertEqual(event.kind, "question")
        # No status line at all, and an unknown status: both unclear.
        external_id = self.dispatch(client_id="task-2")
        (self.inbox / f"{external_id}.md").write_text("Done, I think.\n")
        event = self.poll_one(external_id)
        self.assertEqual(event.kind, "question")
        external_id = self.dispatch(client_id="task-3")
        self.write_reply(external_id, status="banana")
        event = self.poll_one(external_id)
        self.assertEqual(event.kind, "question")

    def test_missing_note_is_unknown_and_never_success(self):
        lane = self.lane()
        events = lane.poll("bb-never-dispatched")
        self.assertEqual([event.kind for event in events], ["unknown"])
        self.assertNotIn("completion", [event.kind for event in events])
        # Polling is read-only: it creates no folders.
        self.assertTrue(self.inbox.is_dir())
        self.assertTrue(self.outbox.is_dir())
        lane_missing = self.lane(inbox=self.root / "nope", outbox=self.root / "nope2")
        self.assertEqual([event.kind for event in lane_missing.poll("bb-x")],
                         ["unknown"])
        self.assertFalse((self.root / "nope").exists())

    def test_note_status_maps_to_progress_failure_or_question(self):
        lane = self.lane()
        external_id = self.dispatch()
        self.assertEqual([event.kind for event in lane.poll(external_id)],
                         ["progress"])
        # Claimed is progress; cancelled is a failure; an unclear
        # status is a question, never a success.
        (self.outbox / f"{external_id}.md").write_text(
            self.note_text(external_id).replace("status: open", "status: claimed"))
        self.assertEqual([event.kind for event in lane.poll(external_id)],
                         ["progress"])
        (self.outbox / f"{external_id}.md").write_text(
            self.note_text(external_id).replace("status: claimed", "status: soup"))
        event = self.poll_one(external_id)
        self.assertEqual(event.kind, "question")


class DispatchIdempotencyTest(BlackboardFixture):
    def test_same_client_id_twice_is_one_file_with_one_id(self):
        task = {"client_id": "same-task", "title": "tidy", "prompt": "Tidy."}
        first = self.lane().dispatch(task)
        self.assertEqual(self.lane().dispatch(task), first)
        # A fresh lane (restart): still one note, unchanged.
        fresh = self.lane()
        self.assertEqual(fresh.dispatch(task), first)
        self.assertEqual(self.note_names(), [f"{first}.md"])
        self.assertEqual(self.note_text(first).count("status: open"), 1)

    def test_dispatch_without_words_refuses(self):
        with self.assertRaises(LaneError):
            self.lane().dispatch({"client_id": "empty", "title": "", "prompt": ""})
        self.assertEqual(self.note_names(), [])


class CancelTest(BlackboardFixture):
    def test_own_untouched_note_is_marked_cancelled_in_place(self):
        lane = self.lane()
        external_id = self.dispatch()
        self.assertTrue(lane.cancel(external_id))
        path = self.outbox / f"{external_id}.md"
        self.assertTrue(path.is_file())  # never moved or deleted
        text = self.note_text(external_id)
        self.assertEqual(text.splitlines()[0], "status: cancelled")
        entries = [line for line in text.splitlines() if line.startswith("- ")]
        self.assertEqual(len(entries), 2)
        self.assertIn("created", entries[0])
        self.assertIn("cancelled", entries[1])
        # This call cancelled nothing: already cancelled.
        self.assertFalse(lane.cancel(external_id))
        self.assertFalse(lane.cancel("bb-never-dispatched"))

    def test_another_ai_s_note_is_never_touched(self):
        external_id = self.dispatch()
        theirs = self.outbox / f"{external_id}.md"
        theirs.write_text(
            "status: claimed\n\n"
            f"Task: tidy the shed\nFrom: Tokenator\nTo: switchboard\n"
            "Ask: Tidy the shed.\nContext:\nReply: working on it\n\n"
            "## Change log\n"
            "- 2026-12-29T10:00:00+00:00 Tokenator claimed the note\n"
            "- 2026-12-29T10:05:00+00:00 Tokenator edited the reply\n",
            encoding="utf-8")
        before = theirs.read_text(encoding="utf-8")
        self.assertFalse(self.lane().cancel(external_id))
        self.assertEqual(theirs.read_text(encoding="utf-8"), before)

    def test_own_note_touched_since_creation_is_left_alone(self):
        lane = self.lane()
        external_id = self.dispatch()
        path = self.outbox / f"{external_id}.md"
        # Claimed since creation.
        path.write_text(self.note_text(external_id).replace(
            "status: open", "status: claimed"))
        self.assertFalse(lane.cancel(external_id))
        # An edited reply also means it is no longer untouched.
        path.write_text(self.note_text(external_id).replace(
            "Reply:", "Reply: half done"))
        self.assertFalse(lane.cancel(external_id))


class ReplyRedactionTest(BlackboardFixture):
    def test_reply_text_is_redacted_in_the_summary(self):
        external_id = self.dispatch()
        self.write_reply(external_id, reply="Done, api_key=supersecretvalue123 used")
        events = self.lane().poll(external_id)
        self.assertEqual([event.kind for event in events], ["completion"])
        self.assertNotIn("supersecretvalue123", events[0].summary)
        self.assertIn("[redacted]", events[0].summary)


class HealthTest(BlackboardFixture):
    def test_health_ok_when_folders_exist(self):
        health = self.lane().health()
        self.assertTrue(health.ok)

    def test_health_reports_missing_file_and_symlink_without_raising(self):
        missing = self.lane(outbox=self.root / "gone")
        health = missing.health()
        self.assertFalse(health.ok)
        self.assertIn("missing", health.detail)
        a_file = self.root / "afile"
        a_file.write_text("not a folder")
        not_dir = self.lane(inbox=a_file)
        health = not_dir.health()
        self.assertFalse(health.ok)
        self.assertIn("not a folder", health.detail)
        link = self.root / "linked"
        link.symlink_to(self.inbox, target_is_directory=True)
        symlinked = self.lane(inbox=link)
        health = symlinked.health()
        self.assertFalse(health.ok)
        self.assertIn("symlink", health.detail)

    def test_health_never_raises_on_a_broken_path(self):
        # A path under a plain file cannot be stat'ed as a folder.
        a_file = self.root / "afile"
        a_file.write_text("x")
        lane = self.lane(outbox=a_file / "sub")
        health = lane.health()  # must not raise
        self.assertFalse(health.ok)


class RegistryTest(BlackboardFixture):
    def test_registry_builds_the_lane_from_real_config_read_only(self):
        configs = registry.load_config(registry.DEFAULT_CONFIG_PATH)
        blackboard = {c.id: c for c in configs if c.adapter == "blackboard"}
        self.assertEqual(set(blackboard), {"tokenator", "antigravity"})
        enabled = [dataclasses.replace(
            config, enabled=True,
            extra={**config.extra,
                   "inbox": str(self.root / config.id / "inbox"),
                   "outbox": str(self.root / config.id / "outbox")})
            for config in (blackboard["tokenator"], blackboard["antigravity"])]
        lanes = registry.load_lanes(configs=enabled)
        self.assertIsInstance(lanes["tokenator"], BlackboardLane)
        self.assertEqual(lanes["tokenator"].target, "Tokenator")
        self.assertEqual(lanes["antigravity"].target, "Antigravity")
        self.assertEqual(lanes["tokenator"].cost_class, "included")
        self.assertFalse(lanes["tokenator"].live)
        # Read-only: building lanes created nothing on disk.
        self.assertFalse((self.root / "tokenator").exists())
        self.assertFalse((self.root / "antigravity").exists())
        self.assertFalse(lanes["tokenator"].health().ok)  # folders not made yet

    def test_lane_identity_is_async_and_non_private(self):
        lane = self.lane()
        self.assertEqual((lane.id, lane.name, lane.live), ("tokenator", "Tokenator", False))
        with self.assertRaises(LaneError):
            lane.converse("session", "hello")


if __name__ == "__main__":
    unittest.main()
