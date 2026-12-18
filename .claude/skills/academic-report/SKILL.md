---
name: academic-report
description: Write or update the academic report in report/ (LaTeX, ITBS template, in English). Use when asked to draft a chapter, add results, figures, tables or references to the report, or to build the PDF.
---

# Academic report (`report/`)

One combined mini-project report (Ala & Wassim, 2026-2027), ITBS template adapted from
TexPage. Body and cover in **English**. Main file
`report/rapport.tex` (name kept so the folder can be re-uploaded to TexPage).

## Layout

```
report/rapport.tex            preamble, cover, order of chapters (\input)
report/frontmatter/           acronyms, dedication, acknowledgment, abstract
report/chapters/              introduction, ch1_state_of_the_art, …, conclusion
report/figures/               logos + generated figures (PNG/PDF)
report/references.bib         BibTeX, style apalike
report/evidence.md            evidence log: our numbers and where they come from
scripts/report/               check_refs.py, claim_audit.py
report/latexmkrc              latexmk + glossaries rules
scripts/report.sh             build → report/build/rapport.pdf (TeX Live TL2025 in Docker)
```

## Rules

1. **Never invent.** Every number (tests, events, throughput, lag, alert counts, sizes)
   comes from something run in this repo (test output, `docs/reports/*`, scripts) or from a
   cited source. Anything not measured yet: `\todo{...}` (renders red). Never fill it with a
   plausible guess.
2. **Cite what you checked.** A reference goes in `references.bib` only after its title,
   authors and venue were verified (paper page, DOI, publisher). Web pages: `howpublished =
   {\url{...}}` + `note = {Accessed YYYY-MM-DD}`. Vendor prices and features are "as published
   at the access date". Vendor benchmarks are labelled as such.
3. **Trace to the repo, outside the text.** Design chapters are written from our specs
   (`docs/specs/`), ADRs, plans, contracts and code, but the report never shows the path of a
   `.md` file: the jury cannot open a private repository. Name the document in words ("the Big
   Data specification"), list the sources in the `%` comment at the top of the chapter, and the
   numbers in `report/evidence.md`. Scripts and code paths may stay when they help.
4. **Figures are generated, not drawn by hand**: diagrams from the plans (TikZ or exported
   from text), screenshots via `scripts/screenshot.sh`, charts from measured data. Put them in
   `report/figures/`, reference with `\ref`, always with a caption.
5. **One chapter per file** in `chapters/`, `\input` from `rapport.tex`. Labels:
   `chap:`, `sec:`, `subsec:`, `tab:`, `fig:`. Acronyms in `frontmatter/acronyms.tex`, used
   with `\gls{}`.
6. **Personal parts** (dedication, acknowledgments, names, supervisor) are written by the
   authors. Leave `\todo` markers; no contact data (emails, phones) anywhere.
7. **Two checks before a chapter is done** (ideas adapted from PaperOrchestra, MIT):
   - `python3 scripts/report/check_refs.py`: every `.bib` entry is found in Crossref (DOI),
     arXiv, OpenAlex or Semantic Scholar with a title match > 70 % and the right year, web
     pages answer, every `\cite` key exists. An entry checked by hand gets
     `xverified = {date: how}`. An UNREACHABLE index is not a pass: retry later.
   - `python3 scripts/report/claim_audit.py`: every number in the chapters has a `\cite` in
     its sentence or table row, or is in `report/evidence.md` with its real source (command,
     test output, file). Fix an UNSUPPORTED number by citing, logging its true source, or
     softening the sentence. **Never add evidence to make it pass.**
8. **Build before saying done**: `./scripts/report.sh` must finish without errors; check the
   log for undefined references or citations (`grep -n "undefined" report/build/rapport.log`).
   Report the remaining `\todo` count: `grep -rc '\\todo{' report/chapters report/frontmatter`.

## Chapter plan

| File | Content | Sources |
|---|---|---|
| `ch1_state_of_the_art` | market solutions, research state of the art, technology comparison | ✅ drafted |
| `ch2_requirements_architecture` | requirements (FR/BD/IN), architecture, contracts | ✅ drafted |
| `ch3_store_and_analytics` | store, `vela_analytics` (capture, consent, outbox, metrics, alerts) | ✅ drafted: plan 0001, ADR 0010, tests |
| `ch4_pipeline` | Kafka, Spark, HDFS, serving, Odoo push | plan 0002, ADR 0011, benchmark report |
| `ch5_ai_agent` | `vela_ai_agent` | ✅ drafted: plan 0003, ADR 0012, ADR 0013 |
| `ch6_tests_results` | acceptance tests, measured results | ✅ drafted: test runs, `docs/reports/` |
