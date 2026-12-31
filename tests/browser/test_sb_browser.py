"""SB-27: a real browser uses the real switchboard, start to finish.

    python3 -B tests/browser/test_sb_browser.py

Needs ``playwright`` with its Chromium, and ``websockets``. Without them
this FAILS; it never skips. It is kept out of ``tests/test_*.py`` so the
ordinary test run needs no browser, and has its own step in CI.

The gateway is the real one, on a free loopback port, with a fake AI, a
temporary home folder and a temporary ledger. Nothing leaves this
machine: the GitHub page is answered here and other addresses are
blocked. The video is kept at ``test-results/switchboard.webm``.
"""
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from switchboard.approvals import ApprovalStore
from switchboard.ledger import Ledger

VIDEO = REPO / "test-results" / "switchboard.webm"
PULL_REQUEST = "https://github.com/example/repo/pull/7"
LANES = {"version": 1, "allow_paid": False, "lanes": [{
    "id": "pi", "name": "Pi", "adapter": "fake", "live": False,
    "cost_class": "free", "private_ok": True, "enabled": True,
    "hang": True,  # its work stays "running", so there is work to see
}]}


def wait_until(check, what, seconds=15):
    end = time.monotonic() + seconds
    while not check():
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.05)


class BrowserTest(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        (self.folder / "lanes.json").write_text(json.dumps(LANES))
        self.token = secrets.token_urlsafe(32)
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        self.gateway = None
        self.addCleanup(self.stop_gateway)
        self.start_gateway()

    # -- the gateway -------------------------------------------------------

    def start_gateway(self):
        # None of this machine's own switchboard settings, and no real home.
        env = {name: value for name, value in os.environ.items()
               if not name.startswith(("SWITCHBOARD_", "VOICE_", "PI_"))}
        env.update(HOME=str(self.folder), USERPROFILE=str(self.folder),
                   SWITCHBOARD_DEVICE_TOKEN=self.token)
        with open(self.folder / "gateway.log", "ab") as log:
            self.gateway = subprocess.Popen(
                [sys.executable, "-B",
                 str(Path(__file__).with_name("gateway_with_fake_ai.py")),
                 str(self.folder), "--port", str(self.port),
                 "--lanes", str(self.folder / "lanes.json"),
                 "--ledger", str(self.folder / "ledger.db")],
                cwd=REPO, env=env, stdout=log, stderr=log)
        wait_until(self.gateway_answers, "the gateway to start")

    def gateway_answers(self):
        if self.gateway.poll() is not None:
            raise AssertionError("the gateway stopped:\n" + (
                self.folder / "gateway.log").read_text(errors="replace"))
        try:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                self.url + "health", timeout=1).close()
            return True
        except OSError:
            return False

    def stop_gateway(self):
        """Stopped dead, as in a crash or a power cut."""
        self.gateway.kill()
        self.gateway.wait()

    def handed_over(self):
        notes = self.folder / "handed-over.txt"
        return notes.read_text(encoding="utf-8").splitlines() if notes.exists() else []

    # -- the page ----------------------------------------------------------

    def open_browser(self):
        playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)
        browser = playwright.chromium.launch()
        self.addCleanup(browser.close)
        size = {"width": 1000, "height": 1200}
        context = browser.new_context(
            viewport=size, record_video_dir=self.folder / "video",
            record_video_size=size)
        context.route(lambda url: not url.startswith(self.url),
                      lambda route: route.abort())
        context.route(PULL_REQUEST, lambda route: route.fulfill(
            content_type="text/html", body="<h1>The pull request</h1>"))
        self.page = context.new_page()
        self.addCleanup(self.keep_video, context, self.page.video)
        self.said = self.page.locator("#conversation")
        self.tasks = self.page.locator("#task-list")
        self.waiting = self.page.locator("#waiting-list")
        self.status = self.page.locator("#connection-status")

    @staticmethod
    def keep_video(context, video):
        context.close()  # finishes the file
        VIDEO.parent.mkdir(exist_ok=True)
        shutil.copyfile(video.path(), VIDEO)
        print(f"video: {VIDEO} ({VIDEO.stat().st_size:,} bytes)")

    def type(self, text):
        self.page.get_by_label("Message", exact=True).fill(text)
        self.page.get_by_role("button", name="Send", exact=True).click()

    def step(self, text):
        print("step:", text, flush=True)

    # -- the story ---------------------------------------------------------

    def test_what_a_user_can_do(self):
        self.open_browser()
        page, said, tasks = self.page, self.said, self.tasks

        self.step("connect with the device token")
        page.goto(self.url)
        page.get_by_label("Device token").fill(self.token)
        page.get_by_role("button", name="Connect", exact=True).click()
        expect(self.status).to_have_text("Connected.")

        self.step("type a task and see it confirmed, then sent")
        self.type("Pi, check the build")
        expect(said).to_contain_text("Pi, task 1, check the build, async")
        expect(tasks).to_contain_text("#1 check the build — Pi · queued")
        wait_until(lambda: self.handed_over() == ["check the build"],
                   "task 1 to reach the AI")

        self.step("cancel a task before it is sent")
        self.type("Pi, paint the fence")
        expect(said).to_contain_text("Pi, task 2, paint the fence, async")
        self.type("cancel that")
        expect(said).to_contain_text("Cancelled Pi, task 2.")
        expect(tasks).not_to_contain_text("paint the fence")

        self.step("reload the page: it reconnects and still knows the work")
        page.reload()
        expect(self.status).to_have_text("Connected.")
        expect(tasks).to_contain_text("#1 check the build — Pi · running")

        self.step("stop the gateway in the middle of a send")
        (self.folder / "stall").touch()
        self.type("Pi, water the plants")
        expect(said).to_contain_text("Pi, task 3, water the plants, async")
        wait_until(lambda: "water the plants" in self.handed_over(),
                   "task 3 to be on its way")
        self.stop_gateway()
        expect(self.status).to_contain_text("Disconnected. Reconnecting in")
        self.type("Pi, feed the cat")
        expect(self.waiting).to_contain_text("Waiting to send: Pi, feed the cat")

        self.step("start it again: the page reconnects and says what is unsure")
        (self.folder / "stall").unlink()
        self.start_gateway()
        expect(self.status).to_have_text("Connected.", timeout=30_000)
        expect(said).to_contain_text(
            "Pi, task 3, water the plants, was being sent when I restarted."
            " I can't tell whether it arrived.")
        expect(tasks).to_contain_text("#3 water the plants — Pi · unknown")
        expect(said).to_contain_text("Pi, task 4, feed the cat, async")
        wait_until(lambda: "feed the cat" in self.handed_over(),
                   "task 4 to reach the AI")
        # Each once: nothing sent twice, and the cancelled one never.
        self.assertEqual(self.handed_over(), [
            "check the build", "water the plants", "feed the cat"])
        self.type("forget task 3")
        expect(said).to_contain_text("I have stopped tracking Pi, task 3.")
        expect(tasks).not_to_contain_text("water the plants")

        self.step("tap an approval card: the real page opens, nothing else")
        ledger = Ledger(str(self.folder / "ledger.db"))
        self.addCleanup(ledger.close)
        approvals = ApprovalStore(ledger)
        card = approvals.request(1, "Merge pull request 7", PULL_REQUEST)
        self.type("show my approvals")
        expect(self.waiting).to_contain_text("Merge pull request 7")
        with page.expect_popup() as opened:
            page.get_by_role("button", name="Tap to open").click()
        expect(opened.value.get_by_role("heading")).to_have_text(
            "The pull request")
        self.assertEqual(opened.value.url, PULL_REQUEST)
        expect(said).to_contain_text("the switchboard executed nothing")
        expect(page.get_by_role("button", name="Tap to open")).to_have_count(0)
        row = approvals.get(card["id"])
        self.assertEqual((row["state"], row["decided_by"]), ("approved", "tap"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
