"""Correction pass by Claude over transcript.md -> transcript.clean.md (app.py runs claude).
Claude sees only the numbered texts of the lines; timestamps and speakers are put back here,
so they stay line for line whatever it answers."""
import re
import unicodedata
from difflib import SequenceMatcher

LINE = re.compile(r"^(\*\*\[\d\d:\d\d:\d\d\] [^*\n]+:\*\*) (.*)$")
ANSWER = re.compile(r"^(\d+)\|\s?(.*)$")
FENCE = re.compile(r"^```\w*$")
# A corrected line may change this many words (share of the line, capped, + slack) before it
# counts as rewritten, not corrected: then the original is kept. Changed = words of the original
# not kept + words that are new, compared ignoring case and punctuation.
MAX_WORD_CHANGE, MAX_CHANGED, WORD_SLACK = 0.3, 20, 3
BATCH_WORDS = 3000   # per claude call: a whole long call would not come back in one answer

PROMPT = """Ниже пронумерованные реплики автоматического транскрипта созвона (распознавание речи, \
«N| текст»). Исправь только явные ошибки распознавания: ослышанные слова, имена и названия — \
по контексту и по словарю терминов; пунктуацию и заглавные буквы.
Нельзя: перефразировать, сокращать, убирать повторы, слова-паразиты и мат, переводить, \
объединять или делить реплики, добавлять то, чего не было сказано. Не уверен — оставь как есть.
Ответ: ровно те же номера по порядку, по одной строке «N| текст» на реплику, без пояснений."""


def parse(md):
    """transcript.md -> [(prefix, text)] of its lines; ValueError on a line of another shape."""
    out = []
    for line in md.split("\n\n"):
        line = line.strip()
        if not line:
            continue
        m = LINE.match(line)
        if not m:
            raise ValueError(f"строка транскрипта не по формату: {line[:60]}")
        out.append((m.group(1), m.group(2)))
    return out


def request(lines, terms):
    """(prompt, stdin) for claude -p."""
    prompt = PROMPT
    if terms:
        prompt += "\nСловарь терминов (правильное написание): " + "; ".join(terms)
    return prompt, "\n".join(f"{i}| {text}" for i, (_, text) in enumerate(lines, 1)) + "\n"


def words(text):
    return "".join(c for c in text.lower() if not unicodedata.category(c).startswith("P")).split()


def rewritten(old, new):
    a, b = words(old), words(new)
    if not b:
        return True
    same = sum(m.size for m in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks())
    return len(a) + len(b) - 2 * same > min(len(a) * MAX_WORD_CHANGE, MAX_CHANGED) + WORD_SLACK


def batches(lines, max_words=BATCH_WORDS):
    """Consecutive runs of lines, each up to max_words words (a longer line goes alone)."""
    out, n = [], 0
    for line in lines:
        w = len(line[1].split())
        if out and n + w > max_words:
            yield out
            out, n = [], 0
        out.append(line)
        n += w
    if out:
        yield out


def apply(lines, answer):
    """Claude's answer -> (corrected lines joined as transcript.md, lines kept as they were
    because they looked rewritten). ValueError unless it has exactly the numbers 1..N in order,
    or if unnumbered text follows a numbered line directly: it may be the rest of a line broken
    in two, and dropping it would lose words silently. Ignored: code fences, a preamble, and a
    note after the last line that a blank row separates from it."""
    got, rows = [], [r.strip() for r in answer.splitlines() if not FENCE.match(r.strip())]
    numbered = [i for i, r in enumerate(rows) if ANSWER.match(r)]
    for i, r in enumerate(rows):
        m = ANSWER.match(r)
        if m:
            got.append((int(m.group(1)), m.group(2).strip()))
        elif r and numbered and numbered[0] < i and (i < numbered[-1] or rows[i - 1]):
            raise ValueError("в ответе Claude текст вне пронумерованных строк")
    if [n for n, _ in got] != list(range(1, len(lines) + 1)):
        raise ValueError(f"Claude вернул {len(got)} реплик из {len(lines)} или сбил нумерацию")
    out, kept = [], 0
    for (prefix, old), (_, new) in zip(lines, got):
        if rewritten(old, new):
            new, kept = old, kept + 1
        out.append(f"{prefix} {new}")
    return "\n\n".join(out) + "\n", kept
