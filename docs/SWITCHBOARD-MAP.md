# What you can do on the Switchboard page

One page, for someone who has never seen it. Steps marked **✓** are done by a
real browser in `tests/browser/test_sb_browser.py` on every change; the rest
are covered by the ordinary tests in `tests/test_sb_*.py` or by hand.

```
 device token ──► connected ──► type "Pi, check the build"
                                        │
                        "Pi, task 1, check the build, async"
                                        │
                   2 seconds to say "cancel that" ──► cancelled, never sent
                                        │
                              sent ──► running ──► done / failed
                                        │
                      something needs you ──► approval card ──► tap
                                                                  │
                                        the GitHub page opens; you act there
```

| You want to | Do this | What happens |
| --- | --- | --- |
| Get in ✓ | Type the device token, **Connect** | "Connected." The token stays in this tab only |
| Give an AI a task ✓ | Start with its name: "Pi, check the build" | It is read back with a number, sent 2 seconds later, and listed under **Tasks** |
| Change your mind ✓ | "cancel that", or "cancel task 2" | Inside 2 seconds it is never sent; later, the AI is asked to stop |
| Reload, or come back ✓ | Nothing | The page reconnects by itself and still lists the open work |
| Type while it is down ✓ | Just type | It sits under **Waiting** and is sent once, on reconnect |
| Survive a restart in mid-send ✓ | Read what it tells you | That task becomes `unknown`: it may or may not have arrived. It is not sent again |
| Close an unknown task ✓ | Check with that AI, then "forget task 3" | It leaves the list |
| Approve something ✓ | "show my approvals", then **Tap to open** | The real GitHub page opens. The Switchboard itself does nothing; you act there |
| Refuse or postpone | "reject 1" or "hold 1" | Recorded. Words can never accept, only a tap can |
| Hear what is going on | "status" | A short summary, then "next" and "repeat" |
| Talk instead of type | **Start call** | Needs the speech engine and a microphone |
| Stop the talking | **Stop speaking**, or "stop" | Silence. No work is cancelled |
| Leave | **Forget token** | This tab disconnects |

An approval card lasts 10 minutes and works once. Only one page can be
connected at a time.

## Run the browser test

```sh
python3 -m pip install playwright==1.61.0 websockets==15.0.1
python3 -m playwright install --only-shell chromium   # a download, once
python3 -B tests/browser/test_sb_browser.py
```

It uses the real gateway with a fake AI, a free port, a temporary home folder
and a temporary ledger, so it never touches the live service or the queue. It
fails, never skips, when the browser is missing. The video is kept at
`test-results/switchboard.webm` (not committed), and with each CI run for 14 days.
