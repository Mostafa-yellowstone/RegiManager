"""Clean what a person pasted before it is saved. No third-party imports, so it is easy to test."""
import re

TOKEN_RE = re.compile(r"rgr_[A-Za-z0-9_-]{43}")
TOKEN_LEN = 47  # "rgr_" + 43 characters


def clean_token(raw: str) -> str | None:
    """Find the runner token inside whatever was pasted (extra words, quotes, spaces, line breaks). None if there is no full token."""
    compact = re.sub(r"\s+", "", raw or "")
    m = TOKEN_RE.search(compact)
    return m.group(0) if m else None


def clean_plain(raw: str) -> str:
    """A password: only trailing line breaks and a surrounding pair of quotes are removed."""
    v = (raw or "").rstrip("\r\n")
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return v
