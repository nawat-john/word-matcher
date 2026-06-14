# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A data-driven keyword-mapping engine for Thai/English medical-underwriting abbreviations. Given free text (e.g. memo messages like `"รับ life+50%EM:HT,DLP,OW"`), it finds known abbreviations/aliases and maps each to its dictionary entry (meaning + full form), with a per-match decision (`auto` vs `review`) and a confidence score. The domain dictionary lives entirely in CSV files under `data/` — **there is no per-case logic in the code**; all knowledge of typos/variants/synonyms belongs in the data.

## Commands

```bash
pip install -r requirements.txt

# Run the matcher's built-in demo / build-warning report (paths relative to data/)
python matcher.py data/wordlist.csv      # __main__ also loads data/aliases_extra.csv

# Run the REST API
uvicorn app:app --reload --port 8000
#   POST /map        {"text": "..."}            -> matches + oov
#   POST /map/batch  {"texts": ["...", ...]}
#   GET  /warnings                              -> build-time collision/alias issues
#   GET  /health
```

There is no test runner or linter configured. `data/testset.csv` (columns `MEMO`, `MEMO_MESSAGE`) is realistic input data, not an automated test harness — any evaluation against it must be written.

Note: `matcher.py`'s `__main__` hardcodes `aliases_extra_path="aliases_extra.csv"` (relative to CWD), while `app.py` uses `data/aliases_extra.csv`. Run from the repo root and pass `data/...` paths accordingly.

## Architecture

The engine is intentionally split into three stages — preserve this separation when extending:

1. **Candidate generation** — `_exact_candidates`, `_fuzzy_candidates`, phrase lookup, and Thai-alias scan each produce `Candidate`s.
2. **Scoring** — similarity 0..1 (exact/phrase = 1.0, fuzzy = `rapidfuzz.fuzz.ratio`/100).
3. **Decision policy** — `_decide` maps candidates to a `Decision` (`AUTO`/`REVIEW`) using thresholds in `Config`.

All thresholds (`Config` in `matcher.py`) are **risk policy, not tuned constants**: `auto_threshold`, `review_floor`, `min_fuzzy_len`, `max_len_diff`, `thai_min_safe_len`. Change behavior by adjusting `Config`, not by special-casing inputs.

### Key design rules (don't violate these)

- **No guessing on ambiguity.** A key that resolves to multiple entries returns *all* candidates and is forced to `REVIEW` (never silently picks one).
- **Collisions surface at build time, not match time.** `_validate()` runs on load and populates `Engine.warnings` (also exposed via `GET /warnings`); a colliding exact key becomes `REVIEW`.
- **OOV discovery.** `find_oov` reports unmatched tokens that *look* like codes (`_CODE_SHAPE`) — these are candidates for expanding the wordlist, not errors.
- **Thai vs Latin are handled on different paths.** Latin/code tokens go through `tokenize` + normalize + exact/fuzzy. Thai aliases are matched by raw substring `find` (no fuzzy), boundary-guarded only by length (`thai_min_safe_len` → short Thai aliases are `REVIEW`).

### Matching order in `Engine.match`

Spans are claimed greedily via a `used[]` mask so matches don't overlap, in priority order: **(1) longest phrases first → (2) per-token exact then fuzzy → (3) Thai substring aliases.** Longer/more-confident matches claim text before weaker ones get a chance.

### Normalization

- `normalize` — NFKC + casefold + strips all separators (for exact/fuzzy single-token keys).
- `normalize_tokens` — same but collapses separators to single spaces (for multi-word phrase keys).

## Data files (`data/`) — this is where domain knowledge goes

- **`wordlist.csv`** — primary dictionary. Columns (positional, by index 0/1/2): abbreviation(s), meaning, full form. The abbreviation cell may hold comma-separated aliases; `/`-joined single tokens are also split into separate aliases (see `split_aliases`). The non-Thai full form is split on `//` and added as additional fuzzy keys.
- **`aliases_extra.csv`** — ops-owned overrides. Columns: `alias`, `entry_key`, `type`, `note`. `entry_key` must equal an existing primary alias (`Entry.key`) from `wordlist.csv`; if it doesn't resolve, a warning is recorded (the alias is dropped, not failed loudly). Add typos/spellings/phrase variants here rather than in code.
