"""Are the numbers of the answer really in the tool results (plan 0003 §3)? Pure functions.

A warning, not a proof: a number can be found and still be used in the wrong sentence."""
import json
import re

NUMBER_RE = re.compile(r"(\d+(?:[.,]\d+)*)(\s*%)?")
# "8 796" in French, often with a no-break space
SPACED_RE = re.compile(r"(?<![\d.,])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?(?!\d)")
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

    def join(match):
        """One number when the tools returned it, else leave it: "5 123" can be two numbers."""
        joined = re.sub(r"\s", "", match[0])
        return joined if _numbers(joined)[0][1] in values else match[0]

    answer = SPACED_RE.sub(join, LIST_MARKER_RE.sub("", answer))
    missing = [text for text, value, percent in _numbers(answer)
               if value not in (percents if percent else values)]
    return list(dict.fromkeys(missing))    # each one once, in order
