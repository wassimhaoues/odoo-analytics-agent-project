"""Are the numbers of the answer really in the tool results (plan 0003 §3)? Pure functions.

A warning, not a proof: a number can be found and still be used in the wrong sentence."""
import json
import re

NUMBER_RE = re.compile(r"(\d+(?:[.,]\d+)*)(\s*%)?")
LIST_MARKER_RE = re.compile(r"^\s*\d+[.)]\s", re.MULTILINE)    # "1. " at the start of a line
ALWAYS_KNOWN = {5.0, 24.0}    # "5-minute windows", "the last 24 hours": our own rules


def _numbers(text):
    """[(as written, value, is a percentage)]"""
    out = []
    for match in NUMBER_RE.finditer(text):
        digits = match[1]
        if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", digits):    # 1,234.5
            digits = digits.replace(",", "")
        digits = digits.replace(",", ".")                          # 30,5
        # 2026.12.17 is not one number: check its parts
        parts = digits.split(".") if digits.count(".") > 1 else [digits]
        out += [(match[0] if len(parts) == 1 else part, float(part), bool(match[2]))
                for part in parts]
    return out


def unverified(answer, question, results):
    """The numbers of the answer found neither in the question nor in the tool results."""
    known = _numbers(question + " " + json.dumps(results, ensure_ascii=False))
    percents = {value for _text, value, percent in known if percent}
    values = {value for _text, value, _percent in known} | ALWAYS_KNOWN
    missing = [text for text, value, percent in _numbers(LIST_MARKER_RE.sub("", answer))
               if value not in (percents if percent else values)]
    return list(dict.fromkeys(missing))    # each one once, in order
