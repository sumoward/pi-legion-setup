"""SB-04: speakable text and the speech queue."""
import unittest

from switchboard.speaker import MAX_CHARS, SpeechQueue, speakable


class Speakable(unittest.TestCase):
    def assertClean(self, sentences):
        for sentence in sentences:
            self.assertLess(len(sentence), 200)
            for junk in ("http", "www.", "`", "*", "#", "/", "\\", "_", "|", "<", ">"):
                self.assertNotIn(junk, sentence)

    def test_plain_sentences(self):
        self.assertEqual(
            speakable("The build passed. Two tests were skipped! Ready?"),
            ["The build passed.", "Two tests were skipped!", "Ready?"])

    def test_missing_full_stop_is_added(self):
        self.assertEqual(speakable("All done"), ["All done."])

    def test_empty_and_nothing_speakable(self):
        self.assertEqual(speakable(""), [])
        self.assertEqual(speakable(None), [])
        self.assertEqual(speakable("```\nprint('hi')\n```"), [])
        self.assertEqual(speakable("---\n\n***"), [])

    def test_code_blocks_and_inline_code_go(self):
        text = ("Fixed it.\n\n```python\nraise SystemExit(secret)\n```\n\n"
                "Run `make test` to check. Indented code follows:\n\n"
                "    import os; os.system('x')\n\nThat is all.")
        out = speakable(text)
        self.assertClean(out)
        joined = " ".join(out)
        for junk in ("SystemExit", "secret", "make test", "import", "os.system"):
            self.assertNotIn(junk, joined)
        self.assertIn("Fixed it.", out)
        self.assertIn("That is all.", out)

    def test_unclosed_fence_drops_the_rest(self):
        self.assertEqual(speakable("Done.\n```\nnever spoken"), ["Done."])

    def test_links_keep_their_words_only(self):
        text = ("See [the report](https://example.com/a/b?x=1) and "
                "https://example.com/raw or www.example.com/page, "
                "mail brian@example.com, or open example.com/docs.")
        out = speakable(text)
        self.assertClean(out)
        joined = " ".join(out)
        self.assertIn("the report", joined)
        for junk in ("example", "@", "brian@"):
            self.assertNotIn(junk, joined)

    def test_hashes_and_tokens_go(self):
        text = ("Merged at a1b2c3d. The digest is sha256: "
                "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08. "
                "Id 550e8400-e29b-41d4-a716-446655440000. "
                "Key Ab3dEf6hIjKlMnOpQrStUv. Version 2026 stays.")
        out = speakable(text)
        self.assertClean(out)
        joined = " ".join(out)
        for junk in ("a1b2c3d", "9f86d081", "550e8400", "Ab3dEf6h", "sha256"):
            self.assertNotIn(junk, joined)
        self.assertIn("2026", joined)

    def test_paths_and_filenames_go(self):
        text = ("Edited /home/brian/code/switchboard/speaker.py and "
                "~/notes/todo.md and tests/test_sb_speaker.py and "
                r"C:\Users\brian\file.txt and ./local/run.sh. "
                "The speaker.py file is ready.")
        out = speakable(text)
        self.assertClean(out)
        joined = " ".join(out)
        for junk in ("home", "notes", "test sb", "Users", "local", "speaker py"):
            self.assertNotIn(junk, joined)
        self.assertIn("The file is ready.", out)

    def test_slash_words_and_dates_stay(self):
        out = speakable("It is read/write, due 28/12/2026, open 24/7.")
        self.assertEqual(out, ["It is read write, due 28/12/2026, open 24/7."])

    def test_markdown_goes_words_stay(self):
        text = ("# Results\n\n**All** *twelve* tests ~~failed~~ passed.\n\n"
                "- first item\n- second `code` item\n\n"
                "> quoted words\n\n| Lane | State |\n| --- | --- |\n"
                "| pi | done |\n")
        out = speakable(text)
        self.assertClean(out)
        self.assertEqual(out[0], "Results.")
        joined = " ".join(out)
        for kept in ("All twelve tests failed passed.", "first item",
                     "second item", "quoted words", "Lane, State.", "pi, done."):
            self.assertIn(kept, joined)

    def test_issue_refs_and_snake_case(self):
        self.assertEqual(
            speakable("PR #66 fixed test_sb_speaker."),
            ["PR number 66 fixed test sb speaker."])

    def test_abbreviations_and_decimals_do_not_split(self):
        self.assertEqual(
            speakable("Dr. Smith paid 3.50 euros, e.g. in cash. Done."),
            ["Dr. Smith paid 3.50 euros, e.g. in cash.", "Done."])

    def test_long_sentence_splits_under_200_keeping_words(self):
        words = [f"word{i}" for i in range(80)]
        text = " ".join(words) + "."
        out = speakable(text)
        self.assertGreater(len(out), 1)
        self.assertClean(out)
        self.assertEqual(" ".join(out).replace(".", "").split(), words)

    def test_long_sentence_prefers_clause_breaks(self):
        text = ("The first part of the report covers the ledger, "
                "the second part covers the router, "
                "the third part covers the speaker, "
                "and the last part covers the gateway and everything after it "
                "that still needs to be said out loud to Brian today.")
        out = speakable(text)
        self.assertClean(out)
        self.assertTrue(all(s.endswith(".") for s in out))

    def test_one_very_long_word_is_hard_split(self):
        out = speakable("x" * 450 + ".")
        self.assertClean(out)
        self.assertEqual("".join(out).replace(".", ""), "x" * 450)

    def test_inline_numbering_and_ip_addresses(self):
        self.assertEqual(
            speakable("1. First do this. 2. Then that."),
            ["First do this.", "Then that."])
        out = speakable("It runs on 127.0.0.1:8791 locally. Version 1.2.0 stays.")
        self.assertEqual(out, ["It runs on locally.", "Version 1.2.0 stays."])

    def test_kitchen_sink(self):
        text = ("## Update \U0001F600\n\nPaul merged [PR #71](https://github.com/x/y) "
                "at deadbeef1234; see `switchboard/core.py` and "
                "/tmp/build.log for **details**. Next: the gateway!")
        out = speakable(text)
        self.assertClean(out)
        joined = " ".join(out)
        for junk in ("github", "deadbeef", "core", "tmp", "\U0001F600"):
            self.assertNotIn(junk, joined)
        self.assertIn("Paul merged PR number 71", joined)
        self.assertIn("Next: the gateway!", out)


class SpeechQueueTests(unittest.TestCase):
    def test_priority_order_then_fifo(self):
        queue = SpeechQueue()
        queue.enqueue("Report one.", "report")
        queue.enqueue("Reply one.", "reply")
        queue.enqueue("Interrupt one.", "interrupt")
        queue.enqueue("Report two.", "report")
        queue.enqueue("Reply two.", "reply")
        queue.enqueue("Interrupt two.", "interrupt")
        spoken = []
        while True:
            item = queue.next()
            if item is None:
                break
            spoken.append(item.text)
        self.assertEqual(spoken, ["Interrupt one.", "Interrupt two.",
                                  "Reply one.", "Reply two.",
                                  "Report one.", "Report two."])

    def test_enqueue_splits_into_sentences(self):
        queue = SpeechQueue()
        items = queue.enqueue("One. Two! See https://example.com.", "reply")
        self.assertEqual([i.text for i in items], ["One.", "Two!", "See."])
        self.assertTrue(all(i.priority == "reply" for i in items))
        self.assertEqual(len(queue), 3)

    def test_enqueue_nothing_speakable(self):
        queue = SpeechQueue()
        self.assertEqual(queue.enqueue("```\ncode\n```"), [])
        self.assertEqual(len(queue), 0)
        self.assertFalse(queue)

    def test_unknown_priority_refused(self):
        with self.assertRaises(ValueError):
            SpeechQueue().enqueue("Hello.", "urgent")

    def test_peek_current_finish(self):
        queue = SpeechQueue()
        queue.enqueue("Hello.", "reply")
        self.assertEqual(queue.peek().text, "Hello.")
        self.assertEqual(len(queue), 1)  # peek does not take it
        item = queue.next()
        self.assertEqual(queue.current, item)
        self.assertEqual(len(queue), 0)  # current is not pending
        self.assertTrue(queue)
        self.assertEqual(queue.finish(), item)
        self.assertIsNone(queue.current)
        self.assertFalse(queue)
        self.assertIsNone(queue.next())

    def test_stop_drops_current_and_replies_keeps_reports(self):
        queue = SpeechQueue()
        queue.enqueue("Report one. Report two.", "report")
        queue.enqueue("Reply one. Reply two.", "reply")
        current = queue.next()
        self.assertEqual(current.text, "Reply one.")
        dropped = queue.stop()
        self.assertEqual(dropped, current)
        self.assertIsNone(queue.current)
        self.assertEqual([i.text for i in queue.pending()],
                         ["Report one.", "Report two."])

    def test_stop_mid_report_keeps_unspoken_report(self):
        queue = SpeechQueue()
        queue.enqueue("First part. Second part. Third part.", "report")
        self.assertEqual(queue.next().text, "First part.")
        queue.stop()
        self.assertEqual(queue.next().text, "Second part.")

    def test_stop_keeps_unspoken_interrupt(self):
        queue = SpeechQueue()
        queue.enqueue("Reply.", "reply")
        queue.enqueue("Paul is blocked.", "interrupt")
        self.assertEqual(queue.next().text, "Paul is blocked.")
        queue.stop()
        self.assertEqual(queue.pending(), [])  # reply dropped, interrupt was current

        queue.enqueue("Reply again.", "reply")
        queue.enqueue("Needs Brian.", "interrupt")
        queue.stop()  # nothing current; reply dropped, interrupt kept
        self.assertEqual([i.text for i in queue.pending()], ["Needs Brian."])

    def test_stop_with_nothing_keeps_reports(self):
        queue = SpeechQueue()
        queue.enqueue("A report.", "report")
        self.assertIsNone(queue.stop())
        self.assertEqual([i.text for i in queue.pending()], ["A report."])

    def test_clear_drops_everything(self):
        queue = SpeechQueue()
        queue.enqueue("Report.", "report")
        queue.enqueue("Interrupt.", "interrupt")
        queue.next()
        queue.clear()
        self.assertEqual(len(queue), 0)
        self.assertIsNone(queue.current)
        self.assertFalse(queue)

    def test_max_chars_is_under_200(self):
        self.assertLess(MAX_CHARS, 200)


if __name__ == "__main__":
    unittest.main()
