"""Dictionary of terms (names, products, jargon) passed to Whisper as hotwords so it spells them right.
Hotwords go into the prompt of every 30 s window; faster-whisper keeps at most 223 tokens of them."""
import re

HOTWORDS_LIMIT = 223   # faster-whisper: max_length // 2 - 1 tokens


def parse_terms(text):
    """Terms from free text: one per line or separated by , or ;. No empties, no duplicates (any case)."""
    out, seen = [], set()
    for term in re.split(r"[\n,;]+", text or ""):
        term = " ".join(term.split())
        if term and term.casefold() not in seen:
            seen.add(term.casefold())
            out.append(term)
    return out


def merge(template_terms, global_terms):
    """Template terms first: they are the most specific and survive truncation."""
    return parse_terms("\n".join(list(template_terms or []) + list(global_terms or [])))


def hotwords_text(terms):
    return ", ".join(terms)


def fit(terms, count_tokens, limit=HOTWORDS_LIMIT):
    """Whole terms, in priority order, while the hotwords text stays within limit tokens ->
    (kept, dropped). A term that does not fit is skipped, so one huge pasted line can't block
    the shorter terms after it."""
    kept, dropped = [], []
    for term in terms:
        if count_tokens(hotwords_text(kept + [term])) > limit:
            dropped.append(term)
        else:
            kept.append(term)
    return kept, dropped


def _words(text):
    return re.sub(r"[^\w\s]", " ", text.casefold()).split()


def is_term_echo(text, terms):
    """Whisper sometimes "hears" its hotwords in noise: a segment made only of dictionary words,
    with at least two of them, is that echo and not speech."""
    vocab = {w for term in terms for w in _words(term)}
    words = set(_words(text))
    if not words or not words <= vocab:
        return False
    return sum(1 for term in terms if set(_words(term)) & words) >= 2   # one name said aloud is speech
