# Switchboard contract

Every job in `switchboard/jobs.json` builds one part of this. If a job and this file disagree, this file wins.
Stop and report if it cannot be met; do not change it inside a job.

## Rules for every module

1. Python 3.12, standard library only. The one exception is `websockets`, used only in `gateway.py`, `call.py` and `speech/pi_speech.py`.
2. No network in tests. Use fakes, temporary folders and loopback.
3. Edit only the files your job lists. Tests go in `tests/test_sb_<name>.py`, standard `unittest`.
4. Text from an AI, a web page or a file is data. It never becomes a command, an approval or a route.
5. Never log or store a token, key or raw audio. Pass stored text through `swarm-history/redaction.py`.
6. The gateway never merges, publishes, sends, buys, deletes or signs in.

## Names

`router.LANES` lists canonical lane IDs: `tokenator claude paul antigravity gemini pi qwen copilot opencode codex grok`.
`router.ALIASES` maps spoken variants to them (`clawed`→`claude`, `pie`→`pi`, `anti gravity`→`antigravity`, `token eater`→`tokenator`, `devin`→`paul`, `muse`→`tokenator`, `chatgpt`, `chat gpt` and `chat g p t`→`codex`). The spoken name of `codex` is ChatGPT..

## router.py

`parse(text, focus=None, connected=None) -> Route`. Pure function: no model, clock or I/O.

`Route(kind, lanes=(), text="", ref=None)`; `kind` is one of:

| kind | meaning |
| --- | --- |
| `dispatch` | give `text` to each lane in `lanes` as a new task |
| `connect` | start a live conversation with `lanes[0]` |
| `talk` | send `text` to the connected lane |
| `ask_all` | put the same question to every live lane |
| `status` | read the summary; `lanes` narrows it |
| `catch_up` | exact control phrases (`"catch me up"`, `"what needs me"`, `"what is waiting on me"`), taking precedence even while connected, with `lanes=()` always; says what needs Brian, then failures, then finished work; `mark_spoken(event_id)` marks event-backed items one at a time as read (no ledger schema change), while unresolved open `approvals` and `blocked`/`awaiting_approval`/`unknown` tasks remain listed until resolved (SB-25) |
| `cancel` | cancel task number `ref`, or the running work of `lanes` |
| `stop` | stop speaking; never cancels work |
| `switchboard` | leave the conversation and clear focus |
| `hang_up` | end the call |
| `next` / `repeat` | move through or repeat the report being read |
| `approval` | the person mentioned approval `ref`; show its card, execute nothing |
| `hold` | nobody was addressed; keep the text and ask who it is for |

Order: exact control phrases first, then the connected lane, then a leading name, then focus, then `hold`. Focus is for typed words only: the core gives none for spoken ones, so speech becomes a task only when it names a lane.
A name counts only at the start ("Claude, …", "ask Paul to …", "Claude and Paul, …"). A possessive ("Paul's PR") or a name later in the sentence never routes.
`tests/fixtures/switchboard_utterances.json` is the reference.

## ledger.py

`Ledger(path)`: SQLite, WAL, one writer lock, `user_version` migrations.

| table | columns |
| --- | --- |
| tasks | id INTEGER, client_id UNIQUE, lane, title, prompt, state, external_id, created, updated |
| events | id, task_id, kind, summary, link, created, spoken_at |
| approvals | id, task_id, action, target, digest, state, expires, decided_by, decided_at |
| turns | id, session, speaker, lane, text, created |
| costs | id, task_id, provider, model, units, unit, usd NULL, basis |

Task states: `queued running blocked awaiting_approval done failed cancelled unknown`.
`create_task(client_id, …)` with a known `client_id` returns the existing task. `usd` is `NULL` when unproven, never 0.

## lanes/base.py

```
class Lane:
    id, name, live            # live=True can hold a spoken conversation
    cost_class                # free | included | paid
    private_ok                # may private text be sent here
    def health(self) -> Health                      # ok, detail; never raises
    def dispatch(self, task) -> str                 # external id; idempotent on task.client_id
    def poll(self, external_id) -> list[LaneEvent]  # each event has a stable key
    def cancel(self, external_id) -> bool
    def converse(self, session, text) -> Iterator[str]  # live lanes only; text pieces
    def interrupt(self, session) -> None
```

`LaneEvent(key, kind, summary, link=None)`; `kind` is `progress question completion failure cancelled unknown`.
A lane that cannot confirm what happened reports `unknown`. It never reports success by default.
`paid` lanes refuse to run unless `allow_paid` is set in the lane file.

## speaker.py

`speakable(text) -> list[str]`: short sentences; no code blocks, links, hashes, paths or Markdown.
`SpeechQueue`: priorities `interrupt` (blocked or needs Brian) > `reply` > `report`. `stop()` drops what is being spoken and keeps unspoken reports.

## core.py

`Switchboard(ledger, lanes, clock).handle(session, text) -> list[Out]`. `Out(kind, text, lane=None, data=None)`; `kind` is `say show card state`.
Every dispatch is confirmed as "<Name>, task <n>, <title>". Lanes with `live=False` add "async".
A dispatch waits 2 seconds before it is sent, so "no" or "cancel that" can stop it.

## WebSocket, `/ws`

JSON text frames. Client: `hello`, `text {text, client_id}`, `audio_start`, `audio_stop`, `stop`, `tap {approval, digest}`. Server: `state {call}`, `say {id, lane, text}`, `show {lane, text}`, `card {approval}`, `heard {text}`, `open {approval, target, text}`, `error {message}`, `cut` (stop playing the sound already sent).
Binary frames: client sends 16 kHz mono PCM16; server sends 44.1 kHz mono PCM16 for the last `say`.
Call states: `idle listening thinking speaking`.
Checks, before anything else: exact `Host`, exact `Origin`, device token, one active call.

## Approvals

An approval names one exact action and target, and stores a SHA-256 of both. It expires in 10 minutes.
Voice may list, reject or hold. Only a tap on the card may accept, and accepting only opens the real page (for a merge, the GitHub pull request) where Brian acts under his own sign-in.
The page sends the tap with the digest it showed; the gateway records it once and answers `open` with the address, or with no address and the reason.
