"""Name and command router for the switchboard (SB-02).

Pure rules only: no model, no clock, no I/O. ``parse`` decides who an
utterance is for; it never executes anything. See ``switchboard/CONTRACT.md``
and ``tests/fixtures/switchboard_utterances.json`` (the reference).

Order: exact control phrases first, then the connected lane, then a leading
name, then focus, then ``hold``. A name counts only at the start of the
utterance; a possessive ("Paul's PR") or a name later in the sentence never
routes. Unknown input returns ``hold`` -- never a guess.
"""

from dataclasses import dataclass

LANES = (
    "tokenator",
    "claude",
    "paul",
    "antigravity",
    "gemini",
    "pi",
    "qwen",
    "copilot",
    "opencode",
    "codex",
    "grok",
)

# Spoken variants -> canonical lane ID. The spoken name of ``codex`` is
# ChatGPT. ``pi swarm`` comes from the reference fixture. Canonical names
# themselves are accepted too (see _NAMES); they are not repeated here.
ALIASES = {
    "clawed": "claude",
    "pie": "pi",
    "pi swarm": "pi",
    "pie swarm": "pi",
    "pi swan": "pi",
    "anti gravity": "antigravity",
    "token eater": "tokenator",
    "devin": "paul",
    "muse": "tokenator",
    "chatgpt": "codex",
    "chat gpt": "codex",
    "chat g p t": "codex",
    "open code": "opencode",
    # What pi-speech 0.2.0 wrote for these names, in ten voices. Not
    # "copy it", which it also wrote: those are ordinary words.
    "quinn": "qwen",
    "quen": "qwen",
    "gwen": "qwen",
    "copperlet": "copilot",
    "coppel it": "copilot",
    "tokener": "tokenator",
    "grouk": "grok",
    "copilet": "copilot",
    "copylet": "copilot",
    "copile it": "copilot",
    "copyl it": "copilot",
    "groak": "grok",
}

_KINDS = frozenset(
    {
        "dispatch",
        "connect",
        "talk",
        "ask_all",
        "status",
        "catch_up",
        "cancel",
        "forget",
        "stop",
        "switchboard",
        "hang_up",
        "next",
        "repeat",
        "approval",
        "hold",
    }
)


@dataclass(frozen=True)
class Route:
    kind: str
    lanes: tuple = ()
    text: str = ""
    ref: int | None = None

    def __post_init__(self):
        if self.kind not in _KINDS:
            raise ValueError(f"unknown route kind: {self.kind!r}")
        object.__setattr__(self, "lanes", tuple(self.lanes))


# Every spoken name (canonical + alias) -> lane ID, longest first so that
# e.g. "chat g p t" wins over any shorter prefix.
_NAMES = {**{lane: lane for lane in LANES}, **ALIASES}
_NAME_FORMS = sorted(
    ((tuple(form.split()), lane) for form, lane in _NAMES.items()),
    key=lambda item: -len(item[0]),
)

_NUMBERS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}

# Exact control phrases (whole utterance, optional leading/trailing "please").
_STOP = {("stop",), ("be", "quiet"), ("stop", "speaking"), ("stop", "talking")}
_SWITCHBOARD = {
    ("switchboard",),
    ("back", "to", "switchboard"),
    ("back", "to", "the", "switchboard"),
    ("return", "to", "switchboard"),
    ("return", "to", "the", "switchboard"),
}
_HANG_UP = {
    ("hang", "up"),
    ("hangup",),
    ("that's", "it"),
    ("thats", "it"),
    ("that's", "all"),
    ("thats", "all"),
    ("goodbye",),
    ("end", "call"),
    ("end", "the", "call"),
}
# Catch up (SB-25): exact phrases, precedence even while connected.
_CATCH_UP = {("catch", "me", "up"), ("what", "needs", "me"),
             ("what", "is", "waiting", "on", "me")}
_NEXT = {("next",), ("next", "one")}
_REPEAT = {
    ("repeat",),
    ("repeat", "that"),
    ("say", "that", "again"),
    ("say", "again"),
}

_CONNECT_PREFIXES = (
    ("put", "me", "through", "to"),
    ("connect", "me", "to"),
    ("connect", "me", "with"),
    ("connect", "to"),
    ("let", "me", "talk", "to"),
    ("i", "want", "to", "talk", "to"),
    # The engine drops or changes the small word. Last: "to" goes first.
    ("put", "me", "through", "the"),
    ("put", "me", "through"),
    ("put", "me", "to"),
)

# Words that turn a leading name into a statement about that lane rather
# than an address to it: "Paul said it was fine" is not an order to Paul.
# Only applied when there is no comma after the name ("Claude, is this
# right?" still dispatches).
_STATEMENT_WORDS = frozenset(
    {"is", "was", "are", "were", "said", "says", "has", "had", "did", "will", "would"}
)

_STRIP = ".,?!;:\"'()[]{}“”‘’"


# Without a comma, "Everyone ..." is only a question to all when it starts
# like one: "Everyone what do you think", not "Everyone said it was fine".
_QUESTION_WORDS = frozenset(
    {"what", "how", "which", "who", "why", "when", "where", "should", "please"}
)
_EVERYONE = frozenset({"everyone", "everybody"})


class _Tok:
    """One normalised token, remembering where it came from.

    ``orig`` is the index of the whitespace-separated word in the original
    text; ``sub`` > 0 means this token is a later piece of a hyphenated or
    comma-joined word ("anti-gravity", "Claude,review"). ``comma`` records
    a comma/semicolon right after this token in the original, which is how
    "Claude, Paul and Pi, review" is told apart from a statement.
    """

    __slots__ = ("word", "orig", "sub", "comma")

    def __init__(self, word, orig, sub, comma):
        self.word = word
        self.orig = orig
        self.sub = sub
        self.comma = comma


def _tokenise(text):
    """Return (original words, normalised tokens). Apostrophes are kept, so
    a possessive like "paul's" never matches the name "paul"."""
    originals = text.replace("’", "'").split()
    tokens = []
    for orig, raw in enumerate(originals):
        pieces = []
        for chunk in raw.replace("-", " ").replace(",", " , ").split():
            if chunk == ",":
                if pieces:
                    pieces[-1][1] = True
                continue
            word = chunk.strip(_STRIP).lower()
            if word:
                separator = chunk.rstrip("\"'”’)]").endswith((";", ":"))
                pieces.append([word, separator])
        for sub, (word, comma) in enumerate(pieces):
            tokens.append(_Tok(word, orig, sub, comma))
    return originals, tokens


def _words(tokens):
    return tuple(tok.word for tok in tokens)


def _text_from(originals, tokens, start):
    """Original wording from normalised token ``start`` onwards, minus
    surrounding sentence punctuation. Falls back to normalised words when
    the remainder starts in the middle of a joined word."""
    if start >= len(tokens):
        return ""
    first = tokens[start]
    if first.sub:
        return " ".join(tok.word for tok in tokens[start:])
    parts = originals[first.orig :]
    parts[0] = parts[0].lstrip(",;:\"'“‘(")
    parts[-1] = parts[-1].rstrip(".,?!;:\"'”’) ")
    return " ".join(part for part in parts if part)


def _match_name(tokens, start):
    """Longest spoken name at ``start`` -> (lane, next index) or None."""
    words = _words(tokens)
    for form, lane in _NAME_FORMS:
        if words[start : start + len(form)] == form:
            return lane, start + len(form)
    return None


def _match_cancel_name(tokens, start):
    """A name before "task N". Only there is "P one" sure to mean Pi."""
    words = _words(tokens)
    if words[start : start + 2] == ("p", "one"):
        return "pi", start + 2
    if words[start : start + 1] == ("p1",):
        return "pi", start + 1
    return _match_name(tokens, start)


def _match_name_list(tokens, start):
    """One or more leading names -> (lanes, next index) or None.

    Names after the first need a separator: "and", or a comma after the
    previous name ("Claude, Paul and Pi, ..."). A bare juxtaposition
    ("Claude Paul said...") is a statement, not a list.
    """
    first = _match_name(tokens, start)
    if first is None:
        return None
    lanes = [first[0]]
    index = first[1]
    while index < len(tokens):
        if tokens[index].word == "and":
            nxt = _match_name(tokens, index + 1)
            if nxt is None:
                break
            lanes.append(nxt[0])
            index = nxt[1]
        elif tokens[index - 1].comma:
            nxt = _match_name(tokens, index)
            if nxt is None:
                break
            lanes.append(nxt[0])
            index = nxt[1]
        else:
            break
    # De-duplicate, keeping order: "Claude and Claude" is one lane.
    return tuple(dict.fromkeys(lanes)), index


def _match_number(tokens, start):
    """A number (digits or words, up to ninety-nine) -> (value, next)."""
    if start >= len(tokens):
        return None
    word = tokens[start].word
    if word.isdigit():
        if not word.isascii() or len(word) > 100:
            return None  # "²", or more digits than any task has
        return int(word), start + 1
    if word not in _NUMBERS:
        return None
    value = _NUMBERS[word]
    index = start + 1
    # Composite: "twenty one".
    if value >= 20 and value % 10 == 0 and index < len(tokens):
        unit = _NUMBERS.get(tokens[index].word)
        if unit is not None and 1 <= unit <= 9:
            value += unit
            index += 1
    return value, index


def _control(originals, tokens, connected=None):
    """Exact control phrases, or None. Runs before everything else."""
    words = _words(tokens)
    # Optional politeness around a control phrase: "please stop",
    # "stop please", "put me through to Claude please".
    core = list(tokens)
    if core and core[0].word == "please":
        core = core[1:]
    if core and core[-1].word == "please":
        core = core[:-1]
    if not core:
        return None
    phrase = _words(core)

    if phrase in _CATCH_UP:
        return Route("catch_up")
    if phrase in _STOP:
        return Route("stop")
    if phrase in _SWITCHBOARD:
        return Route("switchboard")
    if phrase in _HANG_UP:
        return Route("hang_up")
    if phrase in _NEXT:
        return Route("next")
    if phrase in _REPEAT:
        return Route("repeat")

    # Connect: "put me through to Claude", "let me talk to Pi", ...
    for prefix in _CONNECT_PREFIXES:
        if phrase[: len(prefix)] == prefix:
            rest = core[len(prefix) :]
            matched = _match_name(rest, 0)
            if matched is not None and matched[1] == len(rest):
                return Route("connect", lanes=(matched[0],))
            return None

    # Status: "status", "everyone, status", "status of Paul".
    if phrase in {("status",), ("everyone", "status"), ("status", "everyone")}:
        return Route("status")
    if phrase[:1] == ("status",) and phrase[1:2] in {("of",), ("for",)}:
        matched = _match_name_list(core, 2)
        if matched is not None and matched[1] == len(core):
            return Route("status", lanes=matched[0])
        return None

    # Ask everyone: "ask everyone ...", "everyone, ..." (status handled
    # above, so "everyone, status" never lands here).
    if phrase[:2] in {("ask", "everyone"), ("ask", "everybody"), ("ask", "all")}:
        if len(core) > 2:
            return Route("ask_all", text=_text_from(originals, core, 2))
        return None
    if (
        phrase[0] in _EVERYONE
        and len(core) > 1
        and (core[0].comma
             or (connected is None and phrase[1] in _QUESTION_WORDS))
    ):
        return Route("ask_all", text=_text_from(originals, core, 1))

    # Cancel: "cancel task 14", "cancel fourteen", "cancel that",
    # "stop task 14", "stop Paul", "cancel Paul and Claude",
    # "cancel Paul, task 14".
    if phrase[0] in {"cancel", "stop"}:
        rest = core[1:]
        if phrase[0] == "cancel" and _words(rest) in {
            ("that",),
            ("it",),
            ("this",),
        }:
            return Route("cancel")
        start = 2 if phrase[1:2] == ("task",) else 1
        if phrase[0] == "cancel" or start == 2:
            number = _match_number(core, start)
            if number is not None and number[1] == len(core):
                return Route("cancel", ref=number[0])
        named = _match_cancel_name(core, 1)
        if named is not None and phrase[named[1] : named[1] + 1] == ("task",):
            number = _match_number(core, named[1] + 1)
            if number is not None and number[1] == len(core):
                return Route("cancel", lanes=(named[0],), ref=number[0])
        matched = _match_name_list(core, 1)
        if matched is not None and matched[1] == len(core):
            return Route("cancel", lanes=matched[0])
        return None

    # Forget: only with a number, so "forget it" is never a command.
    if phrase[:2] == ("forget", "task"):
        number = _match_number(core, 2)
        if number is not None and number[1] == len(core):
            return Route("forget", ref=number[0])
        return None

    # Approval: "approve 2", "approve two", "show approval 2". Showing the
    # card only; the router executes nothing.
    start = None
    if phrase[0] in {"approve", "approval"}:
        start = 1
    elif phrase[:2] == ("show", "approval"):
        start = 2
    elif phrase[:3] == ("show", "me", "approval"):
        start = 3
    if start is not None:
        if phrase[start : start + 1] in {("task",), ("number",), ("no",)}:
            start += 1
        number = _match_number(core, start)
        if number is not None and number[1] == len(core):
            return Route("approval", ref=number[0])
        return None

    return None


def _leading_dispatch(originals, tokens):
    """A name at the start -> dispatch, or None.

    Forms: "Claude, ...", "clawed review ...", "Hey Claude, ...",
    "Claude and Paul, ...", "ask Paul to ...", "tell Gemini to ...".
    """
    words = _words(tokens)

    # "ask/tell <names> to <text>"
    if words[:1] in {("ask",), ("tell",)}:
        matched = _match_name_list(tokens, 1)
        if matched is not None:
            lanes, index = matched
            if words[index : index + 1] == ("to",) and index + 1 < len(tokens):
                return Route(
                    "dispatch",
                    lanes=lanes,
                    text=_text_from(originals, tokens, index + 1),
                )
        return None

    start = 1 if words[:1] == ("hey",) else 0
    matched = _match_name_list(tokens, start)
    if matched is None:
        return None
    lanes, index = matched
    if index >= len(tokens):
        return None  # A bare name addresses nobody with anything: hold.
    # Statement guard: "Paul said it was fine" (no comma) is about Paul,
    # not to Paul. A comma ("Claude, is this right?") or "hey" is an
    # address, so the guard does not apply there.
    if (
        start == 0
        and not tokens[index - 1].comma
        and tokens[index].word in _STATEMENT_WORDS
    ):
        return None
    text = _text_from(originals, tokens, index)
    if not text:
        return None
    return Route("dispatch", lanes=lanes, text=text)


def _not_for_focus(tokens):
    """True for words that must not become work for the focused lane.

    They name somebody else, or are a command said by halves: "Paul said
    it was fine", "Claude", "ask everyone", "cancel task". Asking who it
    is for is cheap; a wrong task is not.
    """
    words = _words(tokens)
    if words[0] == "please":
        words, tokens = words[1:], tokens[1:]
    if not words:
        return True
    if words[0] in _EVERYONE or words[0] == "cancel" or words[:2] == ("stop", "task"):
        return True
    if words[:3] == ("put", "me", "through"):
        return True  # to a name that was not understood
    if words[0] in {"ask", "tell"} and words[1:2] in {
        ("everyone",), ("everybody",), ("all",)
    }:
        return True
    start = 1 if words[0] in {"ask", "tell", "hey"} else 0
    return _match_name(tokens, start) is not None


def parse(text, focus=None, connected=None):
    """Route one utterance. Pure: no model, clock or I/O.

    ``focus`` is the lane last dispatched to (bare follow-ups go there);
    ``connected`` is the lane holding a live conversation (everything that
    is not a control phrase is talk for that lane). Unknown lane IDs in
    either are ignored rather than trusted.
    """
    if focus not in LANES:
        focus = None
    if connected not in LANES:
        connected = None

    originals, tokens = _tokenise(text or "")
    if not tokens:
        return Route("hold", text="")

    route = _control(originals, tokens, connected)
    if route is not None:
        return route

    full = _text_from(originals, tokens, 0)
    if connected is not None:
        return Route("talk", lanes=(connected,), text=full)

    route = _leading_dispatch(originals, tokens)
    if route is not None:
        return route

    if focus is not None and not _not_for_focus(tokens):
        return Route("dispatch", lanes=(focus,), text=full)

    return Route("hold", text=full)
