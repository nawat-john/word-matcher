"""
matcher.py  -  generic keyword-mapping engine (data-driven, no per-case logic)

ออกแบบให้ generalize ไม่ผูกกับชุดทดสอบใด ๆ:
  * ความรู้เรื่องรูปแปร/typo/synonym อยู่ใน "ไฟล์ข้อมูล" (aliases_extra.csv) ไม่ใช่โค้ด
  * แยก 3 ขั้นชัดเจน:  candidate generation -> scoring -> decision policy
  * ไม่เดาเมื่อกำกวม: key ที่ชี้หลาย entry => คืน candidate ทั้งหมด + REVIEW
  * ค้นพบของที่ไม่รู้จัก: token หน้าตาเหมือนตัวย่อแต่จับไม่ได้ => รายงานเป็น OOV
  * validate ตอน build: ชน (collision) / alias อันตราย ถูกรายงานตั้งแต่โหลด ไม่เงียบ

threshold ทั้งหมดเป็น "นโยบายความเสี่ยง" ที่ตั้งค่าได้จากภายนอก ไม่ใช่ค่าจูนตายตัว
"""
import re
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional
import pandas as pd
from rapidfuzz import fuzz

_SEP = re.compile(r"[\s/.\-_,;:()\[\]{}'\"+*%#=]+")
_THAI = re.compile(r"[\u0E00-\u0E7F]")
_LATIN_RUN = re.compile(r"[A-Za-z0-9][A-Za-z0-9/.\-+']*")
# token หน้าตาเหมือน "รหัส/ตัวย่อ" : มีตัวอักษรอย่างน้อยหนึ่ง ยาว 2-10 (ปรับได้)
_CODE_SHAPE = re.compile(r"^(?=.*[A-Za-z])[A-Za-z0-9]{2,10}$")


def normalize(s: str) -> str:
    if s is None:
        return ""
    return _SEP.sub("", unicodedata.normalize("NFKC", str(s)).casefold()).strip()


def normalize_tokens(s: str) -> str:
    if s is None:
        return ""
    s = unicodedata.normalize("NFKC", str(s)).casefold()
    return re.sub(r"\s+", " ", _SEP.sub(" ", s)).strip()


class Decision(str, Enum):
    AUTO = "auto"        # มั่นใจ ใช้ได้เลย
    REVIEW = "review"    # ต้องให้คนยืนยัน (คะแนนกลาง หรือ กำกวม)
    # ไม่ผ่านเกณฑ์ = ไม่คืนเป็น match แต่ token นั้นอาจไปโผล่ใน oov


@dataclass
class Config:
    auto_threshold: float = 0.95     # fuzzy ต้องสูงกว่านี้ + ไม่กำกวม จึงจะ AUTO
    review_floor: float = 0.82       # ต่ำกว่านี้ทิ้ง
    min_fuzzy_len: int = 4           # ตัวย่อสั้นกว่านี้ห้าม fuzzy
    max_len_diff: int = 2            # length-guard ของ fuzzy
    thai_min_safe_len: int = 4       # alias ไทยสั้นกว่านี้ -> REVIEW (กันชนขอบคำ)


@dataclass
class Entry:
    key: str                  # alias หลัก (คีย์อ้างอิง entry)
    aliases: list
    full: Optional[str]
    meaning: Optional[str]
    row: int


@dataclass
class Candidate:
    entry: Entry
    similarity: float         # 0..1
    method: str


@dataclass
class Match:
    text: str
    start: int
    end: int
    decision: Decision
    confidence: float
    method: str
    candidates: list          # >1 เมื่อกำกวม
    @property
    def best(self):
        return self.candidates[0].entry

    def to_dict(self):
        return {
            "text": self.text, "start": self.start, "end": self.end,
            "decision": self.decision.value, "confidence": self.confidence,
            "method": self.method, "ambiguous": len(self.candidates) > 1,
            "candidates": [{
                "matched_alias": c.entry.key, "aliases": c.entry.aliases,
                "full": c.entry.full, "meaning": c.entry.meaning,
                "row": c.entry.row, "similarity": round(c.similarity, 3),
            } for c in self.candidates],
        }


def split_aliases(raw: str) -> list:
    out = []
    for piece in str(raw).split(","):
        p = piece.strip()
        if not p:
            continue
        out.append(p)
        if "/" in p and " " not in p:
            out += [x.strip() for x in p.split("/") if x.strip()]
    seen, uniq = set(), []
    for a in out:
        if a.lower() not in seen:
            seen.add(a.lower()); uniq.append(a)
    return uniq


class Engine:
    def __init__(self, wordlist_path: str,
                 aliases_extra_path: Optional[str] = None,
                 config: Config = Config()):
        self.cfg = config
        self.entries: list[Entry] = []
        self._by_key: dict[str, Entry] = {}        # normalized alias หลัก -> entry
        self.exact: dict[str, list] = {}           # norm_key -> [Entry,...] (เก็บลิสต์เพื่อจับ collision)
        self.phrases: dict[int, dict] = {}         # n -> {norm_phrase: [Entry,...]}
        self.fuzzy_keys: list[tuple] = []          # (norm_key, Entry)
        self.thai_aliases: list[tuple] = []        # (raw_thai, Entry)
        self.warnings: list[str] = []              # ผลของการ validate ตอน build

        self._load_source(wordlist_path)
        if aliases_extra_path:
            self._load_extra(aliases_extra_path)
        self._validate()

    # ---------- BUILD ----------
    def _add_alias(self, alias: str, entry: Entry, fuzzy=True):
        key = normalize(alias)
        if not key:
            return
        toks = normalize_tokens(alias)
        if len(toks.split()) >= 2:
            self.phrases.setdefault(len(toks.split()), {}) \
                .setdefault(toks, []).append(entry)
        else:
            self.exact.setdefault(key, []).append(entry)
        if fuzzy and len(key) >= self.cfg.min_fuzzy_len:
            self.fuzzy_keys.append((key, entry))

    def _load_source(self, path):
        df = pd.read_csv(path)
        c_ab, c_mean, c_full = df.columns[0], df.columns[1], df.columns[2]
        for i, r in df.iterrows():
            full = None if pd.isna(r[c_full]) else str(r[c_full]).strip()
            mean = None if pd.isna(r[c_mean]) else str(r[c_mean]).strip()
            aliases = split_aliases(r[c_ab])
            entry = Entry(aliases[0] if aliases else f"row{i}", aliases, full, mean, i)
            self.entries.append(entry)
            self._by_key[normalize(entry.key)] = entry
            for a in aliases:
                (self.thai_aliases.append((a, entry)) if _THAI.search(a)
                 else self._add_alias(a, entry))
            if full and not _THAI.search(full):
                for piece in re.split(r"//", full):
                    piece = piece.strip()
                    if len(piece) >= self.cfg.min_fuzzy_len:
                        self._add_alias(piece, entry)

    def _load_extra(self, path):
        """ไฟล์ข้อมูลที่ ops เป็นเจ้าของ: alias, entry_key, type, note
           entry_key = alias หลักที่มีอยู่แล้วใน wordlist (ใช้ผูกไป entry เดิม)"""
        df = pd.read_csv(path).fillna("")
        for _, r in df.iterrows():
            alias = str(r["alias"]).strip()
            target = self._by_key.get(normalize(str(r["entry_key"])))
            if not alias:
                continue
            if not target:
                self.warnings.append(
                    f"[extra] entry_key not found: {r['entry_key']!r} (alias {alias!r})")
                continue
            if _THAI.search(alias):
                self.thai_aliases.append((alias, target))
            else:
                self._add_alias(alias, target)

    def _validate(self):
        """รายงานปัญหาตั้งแต่ build แทนที่จะพังเงียบตอน match"""
        for key, ents in self.exact.items():
            uniq = {e.row for e in ents}
            if len(uniq) > 1:
                rows = sorted(uniq)
                self.warnings.append(
                    f"[collision] '{key}' -> rows {rows} "
                    f"({[self.entries[r].key for r in rows]}) : จะถูกตั้งเป็น REVIEW")
        for key in self.exact:
            if len(key) < 2:
                self.warnings.append(f"[risky] alias สั้นเกินไป: '{key}'")

    # ---------- TOKENIZE ----------
    def tokenize(self, text):
        out = []
        for m in _LATIN_RUN.finditer(text):
            raw = m.group().strip("/.-+'")
            if raw:
                out.append((raw, m.start(), m.start() + len(raw)))
        return out

    # ---------- CANDIDATE -> SCORE -> DECIDE ----------
    def _exact_candidates(self, key):
        ents = self.exact.get(key, [])
        uniq = {e.row: e for e in ents}
        return [Candidate(e, 1.0, "exact") for e in uniq.values()]

    def _fuzzy_candidates(self, key):
        if len(key) < self.cfg.min_fuzzy_len:
            return []
        best, best_sc = None, 0.0
        for ckey, ent in self.fuzzy_keys:
            if abs(len(ckey) - len(key)) > self.cfg.max_len_diff:
                continue
            sc = fuzz.ratio(key, ckey)
            if sc > best_sc:
                best, best_sc = ent, sc
        if best and best_sc / 100 >= self.cfg.review_floor:
            return [Candidate(best, best_sc / 100, "fuzzy")]
        return []

    def _decide(self, cands):
        if not cands:
            return None, Decision.REVIEW, 0.0
        if len(cands) > 1:                       # กำกวม -> ให้คนตัดสิน
            return cands, Decision.REVIEW, round(max(c.similarity for c in cands), 3)
        c = cands[0]
        if c.method == "exact":
            return cands, Decision.AUTO, 1.0
        # fuzzy: auto ได้เฉพาะคะแนนสูงมาก
        dec = Decision.AUTO if c.similarity >= self.cfg.auto_threshold else Decision.REVIEW
        return cands, dec, round(c.similarity, 3)

    def match(self, text: str):
        text = str(text)
        used = [False] * (len(text) + 1)
        claim = lambda s, e: [used.__setitem__(i, True) for i in range(s, e)]
        free = lambda s, e: not any(used[i] for i in range(s, e))
        toks = self.tokenize(text)
        matches: list[Match] = []

        # 1) phrase (ยาวก่อน)
        max_n = max(self.phrases.keys(), default=1)
        for n in range(min(max_n, len(toks)), 1, -1):
            table = self.phrases.get(n, {})
            for i in range(len(toks) - n + 1):
                win = toks[i:i + n]
                s, e = win[0][1], win[-1][2]
                key = normalize_tokens(" ".join(w[0] for w in win))
                if key in table and free(s, e):
                    ents = list({en.row: en for en in table[key]}.values())
                    cands = [Candidate(en, 1.0, "phrase") for en in ents]
                    c, dec, conf = self._decide(cands)
                    matches.append(Match(text[s:e], s, e, dec, conf, "phrase", c))
                    claim(s, e)

        # 2) token: exact -> fuzzy
        for raw, s, e in toks:
            if not free(s, e):
                continue
            key = normalize(raw)
            cands = self._exact_candidates(key) or self._fuzzy_candidates(key)
            if cands:
                c, dec, conf = self._decide(cands)
                matches.append(Match(text[s:e], s, e, dec, conf,
                                     cands[0].method, c))
                claim(s, e)

        # 3) thai alias (boundary-guarded by length policy)
        for raw_thai, ent in self.thai_aliases:
            idx = text.find(raw_thai)
            while idx != -1:
                if free(idx, idx + len(raw_thai)):
                    dec = (Decision.AUTO if len(raw_thai) >= self.cfg.thai_min_safe_len
                           else Decision.REVIEW)
                    matches.append(Match(raw_thai, idx, idx + len(raw_thai), dec,
                                         1.0, "thai", [Candidate(ent, 1.0, "thai")]))
                    claim(idx, idx + len(raw_thai))
                idx = text.find(raw_thai, idx + 1)

        matches.sort(key=lambda m: m.start)
        return matches

    def find_oov(self, text: str, matches=None):
        """token หน้าตาเหมือนตัวย่อแต่จับไม่ได้ -> ตัวเลือกขยาย wordlist"""
        matches = self.match(text) if matches is None else matches
        covered = set()
        for m in matches:
            covered.update(range(m.start, m.end))
        oov = []
        for raw, s, e in self.tokenize(text):
            if any(i in covered for i in range(s, e)):
                continue
            if _CODE_SHAPE.match(raw) and not raw.isdigit():
                oov.append(raw)
        return oov


if __name__ == "__main__":
    import sys
    eng = Engine(sys.argv[1] if len(sys.argv) > 1 else "wordlist.csv",
                 aliases_extra_path="aliases_extra.csv")
    print("BUILD WARNINGS:")
    for w in eng.warnings:
        print("  ", w)
    print("\nDEMO:")
    for t in ["ME,HIV,BK,LAQ", "เสนอรับ Boderline std.",
              "รับ life+50%EM:HT,DLP,OW", "ยกเลิก media ตามระบบ"]:
        ms = eng.match(t)
        print("\n", t)
        for m in ms:
            tag = "" if not m.to_dict()["ambiguous"] else " *AMBIGUOUS*"
            print(f"   {m.text} [{m.decision.value} {m.confidence}{tag}] "
                  f"-> {m.best.key} | {m.best.meaning}")
        oov = eng.find_oov(t, ms)
        if oov:
            print("   OOV:", oov)
