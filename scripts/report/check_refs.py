#!/usr/bin/env python3
"""Verify that every reference in report/references.bib exists and matches its entry.

Adapted from the citation-verification rules of PaperOrchestra (MIT,
github.com/Ar9av/PaperOrchestra, literature-review-agent): a fuzzy title match above 70 %
against an index, plus a year check. Standard library only, our own code.

Per entry, first applicable method wins:
  doi    -> Crossref  /works/<doi>          (title ratio > 70, year equal)
  arXiv  -> arXiv API id_list=<id>          (title ratio > 70)
  paper  -> OpenAlex, then Semantic Scholar title search (best ratio > 70, year +-1)
  url    -> HTTP GET, status < 400          (web pages: reachability only)
  else   -> MANUAL (print, a human checks it)

Also: \\cite keys used in the chapters but missing from the .bib (error), and .bib entries
never cited (warning).

An entry checked by hand carries `xverified = {date: how}` (ignored by BibTeX); it is then
reported as MANUAL instead of failing when no index finds it.

Exit 0 = all verified or manual, 1 = a mismatch, missing key or unreachable URL.
Network failures of an index are reported as UNREACHABLE, never as verified.

Usage:  python3 scripts/report/check_refs.py [--offline]
        --offline: only the cite/bib cross-check (used by CI)
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "report"
UA = {"User-Agent": "vela-report-check/1.0"}  # generic client name, no contact data
THRESHOLD = 70


def norm(text):
    text = re.sub(r"\\[a-zA-Z]+|[{}]", " ", text).lower()
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", text).split())


def ratio(a, b):
    return round(SequenceMatcher(None, norm(a), norm(b)).ratio() * 100)


def parse_bib(text):
    entries = {}
    for m in re.finditer(r"@(\w+)\{([^,]+),(.*?)\n\}", text, re.S):
        kind, key, body = m.group(1).lower(), m.group(2).strip(), m.group(3)
        fields = {f.lower(): v.strip() for f, v in
                  re.findall(r"(\w+)\s*=\s*\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}", body)}
        entries[key] = {"kind": kind, **fields}
    return entries


def cited_keys():
    keys = set()
    for tex in list(ROOT.glob("chapters/*.tex")) + list(ROOT.glob("frontmatter/*.tex")):
        for group in re.findall(r"\\cite[a-z]*\{([^}]+)\}", tex.read_text()):
            keys.update(k.strip() for k in group.split(","))
    return keys


def get(url, timeout=20, tries=4):
    """GET with retries on 429 (rate limit) and 5xx: waits 3, 6, 12 s."""
    for attempt in range(tries):
        req = urllib.request.Request(url, headers=UA)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed hosts
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code != 429 and exc.code < 500 or attempt == tries - 1:
                raise
            time.sleep(3 * 2 ** attempt)
    raise RuntimeError("unreachable")


def check_doi(e):
    _, body = get("https://api.crossref.org/works/" + urllib.parse.quote(e["doi"]))
    msg = json.loads(body)["message"]
    title = " ".join((msg.get("title") or [""])[:1] + (msg.get("subtitle") or [])[:1])
    date = (msg.get("issued", {}).get("date-parts") or [[]])[0]
    year = date[0] if date else None
    r = ratio(e.get("title", ""), title)
    ok = r > THRESHOLD and (not year or str(year) == e.get("year", str(year)))
    return ok, f"crossref ratio={r} year={year}: {title[:70]}"


def check_arxiv(e, arxiv_id):
    _, body = get("https://export.arxiv.org/api/query?id_list=" + arxiv_id)
    titles = re.findall(r"<entry>.*?<title>(.*?)</title>", body.decode(), re.S)
    title = " ".join(titles[0].split()) if titles else ""
    r = ratio(e.get("title", ""), title)
    return r > THRESHOLD, f"arxiv {arxiv_id} ratio={r}: {title[:70]}"


def check_openalex(e):
    q = urllib.parse.urlencode({"search": norm(e["title"]), "per-page": 5})
    _, body = get("https://api.openalex.org/works?" + q)
    best = (0, None, "")
    for hit in json.loads(body).get("results", []):
        best = max(best, (ratio(e["title"], hit.get("title") or ""), hit.get("publication_year"),
                          hit.get("title") or ""), key=lambda t: t[0])
    r, year, title = best
    year_ok = not year or not e.get("year", "").isdigit() or abs(int(e["year"]) - year) <= 1
    return r > THRESHOLD and year_ok, f"openalex ratio={r} year={year}: {title[:70]}"


def check_s2(e):
    q = urllib.parse.urlencode({"query": norm(e["title"]), "limit": 5, "fields": "title,year"})
    _, body = get("https://api.semanticscholar.org/graph/v1/paper/search?" + q)
    best = (0, None, "")
    for hit in json.loads(body).get("data", []):
        best = max(best, (ratio(e["title"], hit.get("title", "")), hit.get("year"),
                          hit.get("title", "")), key=lambda t: t[0])
    r, year, title = best
    year_ok = not year or not e.get("year", "").isdigit() or abs(int(e["year"]) - year) <= 1
    return r > THRESHOLD and year_ok, f"s2 ratio={r} year={year}: {title[:70]}"


def check_url(url):
    try:
        status, _ = get(url)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):  # site blocks scripts: a human must open it
            return None, f"MANUAL: http {exc.code}, site blocks scripts; open {url}"
        raise
    return status < 400, f"http {status}"


def verify(key, e):
    arxiv = re.search(r"arXiv:(\d{4}\.\d{4,5})", e.get("howpublished", "") + e.get("note", ""))
    url = re.search(r"\\url\{([^}]+)\}", e.get("howpublished", ""))
    if e.get("doi"):
        return check_doi(e)
    if arxiv:
        return check_arxiv(e, arxiv.group(1))
    if e["kind"] in ("article", "inproceedings", "incollection") and e.get("title"):
        ok, detail = check_openalex(e)
        if ok:
            return ok, detail
        time.sleep(1.1)  # Semantic Scholar public endpoint: about 1 request per second
        return check_s2(e)
    if url:
        return check_url(url.group(1))
    return None, "MANUAL: no doi, arXiv id or url; check by hand"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()
    entries = parse_bib((ROOT / "references.bib").read_text())
    used = cited_keys()
    failed = False
    for key in sorted(used - entries.keys()):
        print(f"MISSING   {key}: cited but not in references.bib")
        failed = True
    for key in sorted(entries.keys() - used):
        print(f"UNUSED    {key}: in references.bib but never cited (warning)")
    if args.offline:
        return 1 if failed else 0
    for key, e in entries.items():
        try:
            ok, detail = verify(key, e)
        except Exception as exc:  # noqa: BLE001 - any network/parse error is reported, not hidden
            ok, detail = False, f"UNREACHABLE: {type(exc).__name__}: {exc}"
        if not ok and e.get("xverified"):  # checked by a person, recorded in the entry
            ok, detail = None, f"MANUAL (xverified {e['xverified'][:60]}) | auto: {detail[:40]}"
        label = "MANUAL" if ok is None else "OK" if ok else "CHECK"
        failed |= ok is False
        print(f"{label:9} {key}: {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
