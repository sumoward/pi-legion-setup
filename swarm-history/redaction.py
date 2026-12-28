"""One place that decides what looks like a secret in anything the swarm displays."""
import re

LABELLED = re.compile(
    r'''(?i)(["']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|'''
    r'''password|passwd|secret|client[_-]?secret|authorization)["']?\s*[:=]\s*)'''
    r'''("[^"]*"|'[^']*'|[^\s,}\]]+)''')
BEARER = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=!-]+")
AUTH_TOKEN = re.compile(r"(?i)(authorization[\"']?\s*[:=]\s*[\"']?token\s+)[^\s\"',}]+")
COOKIE = re.compile(r"(?i)\b((?:set-)?cookie[\"']?\s*:\s*)[^\r\n\"']+")
BARE = re.compile(
    r"\b(?:gh[opusr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}|hf_[A-Za-z0-9]{20,}|gsk_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{35}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}|tskey-[a-z]+-[A-Za-z0-9-]{10,}"
    r"|eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,})(?![A-Za-z0-9_])")
URL_CREDENTIAL = re.compile(r"(?i)(https?://)[^/@\s:]+:[^/@\s]+@")
SPACED = re.compile(
    r"(?i)\b(password|passwd|api[_ ]?key|access[_ ]?token|secret|cookie|session[_ ]?id)"
    r"(\s+(?:is\s+)?)(\S+)")


def redact(text):
    """Structured secrets only: safe for compact JSON and source text."""
    text = URL_CREDENTIAL.sub(r"\1[redacted]@", str(text or ""))
    text = COOKIE.sub(r"\1[redacted]", text)
    text = BARE.sub("[redacted]", text)
    text = AUTH_TOKEN.sub(r"\1[redacted]", text)
    text = BEARER.sub(r"\1 [redacted]", text)
    return LABELLED.sub(r"\1[redacted]", text)


def redact_line(text):
    """Also catch a secret named in prose, such as "password is hunter2"."""
    return SPACED.sub(r"\1\2[redacted]", redact(text))
