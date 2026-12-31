"""Start the real switchboard gateway for the browser test (SB-27).

Everything is ``switchboard.gateway.main`` as it ships. Only the fake
lane gets two extras: it writes down each task it is handed, and while
the file ``stall`` exists it never finishes taking one, so the test can
stop the gateway in the middle of a send.

    python gateway_with_fake_ai.py FOLDER [gateway arguments]
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from switchboard import gateway
from switchboard.lanes.fake import FakeWorkLane

folder = Path(sys.argv[1])
take = FakeWorkLane._dispatch


def take_and_note(self, task):
    with open(folder / "handed-over.txt", "a", encoding="utf-8") as notes:
        notes.write(task["title"] + "\n")
    while (folder / "stall").exists():
        time.sleep(0.05)
    return take(self, task)


FakeWorkLane._dispatch = take_and_note
if sys.platform == "win32":  # no signal handlers there; the test kills it
    asyncio.AbstractEventLoop.add_signal_handler = lambda *args: None
sys.exit(gateway.main(sys.argv[2:]))
