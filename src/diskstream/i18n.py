"""One interface language per process; Russian source text is the fallback."""

from .english import MESSAGES

LANGUAGES = {"ru": "Русский", "en": "English"}
CATALOGS = {"ru": {}, "en": MESSAGES}
_messages = CATALOGS["ru"]


def set_language(code: str) -> None:
    global _messages
    _messages = CATALOGS.get(code, CATALOGS["ru"])


def tr(source: str, *args) -> str:
    text = _messages.get(source, source)
    return text.format(*args) if args else text
