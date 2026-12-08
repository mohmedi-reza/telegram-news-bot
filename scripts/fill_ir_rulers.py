#!/usr/bin/env python3
"""Re-fetch IR historical monarchs and audit government coverage gaps."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.history.monarchs import historical_rulers_for_country, merge_rulers

OUT = ROOT / "miniapp" / "public" / "data" / "history" / "IR.json"
SITE = ROOT / "_site" / "data" / "history" / "IR.json"

MAJOR = {"empire", "kingdom", "sultanate", "emirate", "caliphate", "republic", "khanate", "theocracy"}


def _select_govs(polities: list[dict]) -> list[dict]:
    cands = [p for p in polities if p.get("pinned") or str(p.get("type") or "").lower() in MAJOR]
    pinned = [p for p in cands if p.get("pinned")]
    picked: dict[str, dict] = {}

    def add(p: dict) -> None:
        k = str(p.get("id") or p.get("name_en") or "")
        if k and k not in picked:
            picked[k] = p

    for p in pinned:
        add(p)
    for p in cands:
        n = str(p.get("name_en") or "").lower()
        if (
            re.search(r"\b(qajar|pahlavi)\s+iran\b", n)
            or "islamic republic of iran" in n
            or p.get("end_year") is None
        ):
            add(p)
    return sorted(
        picked.values(),
        key=lambda p: (p.get("start_year") is None, p.get("start_year") or 0),
    )


def _tokens(p: dict) -> list[str]:
    blob = f"{p.get('name_en')} {p.get('name_fa')} {p.get('id')}".lower()
    rules = [
        (r"هخامن|achaemen", ["هخامن", "achaemen"]),
        (r"ماد|median", ["ماد", "median"]),
        (r"ایلام|elam", ["ایلام", "elam"]),
        (r"سلوک|seleuc", ["سلوک", "seleuc"]),
        (r"اشکان|parthia|arsacid", ["اشکان", "parth", "arsacid"]),
        (r"ساسان|sasan", ["ساسان", "sasan"]),
        (r"سامان|saman", ["سامان", "saman"]),
        (r"بویه|buyid", ["بویه", "buyid"]),
        (r"سلجوق|seljuk", ["سلجوق", "seljuk"]),
        (r"خوارزم|khwarazm", ["خوارزم", "khwarazm"]),
        (r"ایلخان|ilkhan", ["ایلخان", "ilkhan"]),
        (r"تیمور|timurid", ["تیمور", "timur"]),
        (r"صفوی|safavid", ["صفوی", "safavid"]),
        (r"افشار|afshar", ["افشار", "afshar"]),
        (r"زند|zand", ["زند", "zand"]),
        (r"قاجار|qajar", ["قاجار", "qajar"]),
        (r"پهلوی|pahlavi", ["پهلوی", "pahlavi"]),
        (r"islamic republic", ["اسلامی", "خمینی", "خامن"]),
    ]
    out: list[str] = []
    for rx, toks in rules:
        if re.search(rx, blob, re.I):
            out.extend(toks)
    return out


def _dyn(r: dict, p: dict) -> int:
    blob = f"{r.get('name_fa')} {r.get('dynasty_fa')} {r.get('position_fa')}".lower()
    return sum(1000 for t in _tokens(p) if t.lower() in blob)


def _fits(r: dict, p: dict) -> bool:
    a0, a1 = r.get("start_year"), r.get("end_year")
    b0, b1 = p.get("start_year"), p.get("end_year")
    if a1 is None:
        return a0 is not None and (b0 is None or a0 >= b0) and (b1 is None or a0 <= b1)
    A0 = -10**9 if a0 is None else a0
    A1 = 10**9 if a1 is None else a1
    B0 = -10**9 if b0 is None else b0
    B1 = 10**9 if b1 is None else b1
    return min(A1, B1) - max(A0, B0) >= 0


def audit(data: dict) -> list[tuple[str, int]]:
    govs = _select_govs(data.get("polities") or [])
    buckets = {id(p): [] for p in govs}
    for r in data.get("rulers") or []:
        dyn_homes = [p for p in govs if _dyn(r, p) > 0]
        if dyn_homes:
            def dist(p: dict) -> int:
                rs = r.get("start_year")
                re_ = r.get("end_year") if r.get("end_year") is not None else rs
                ps, pe = p.get("start_year"), p.get("end_year")
                if rs is None:
                    return 10**9
                if _fits(r, p):
                    return 0
                if re_ is not None and ps is not None and re_ < ps:
                    return ps - re_
                if pe is not None and rs > pe:
                    return rs - pe
                return 10**9

            best = min(dyn_homes, key=dist)
            buckets[id(best)].append(r)
        else:
            cands = [p for p in govs if _fits(r, p)]
            if not cands:
                continue
            best = min(cands, key=lambda p: ((p.get("end_year") or 2026) - (p.get("start_year") or 0)))
            buckets[id(best)].append(r)

    rows = []
    print(f"{'government':42} {'span':18} rulers")
    for p in govs:
        n = len(buckets[id(p)])
        span = f"{p.get('start_year')}–{p.get('end_year')}"
        print(f"{(p.get('name_en') or '')[:42]:42} {span:18} {n}")
        rows.append((p.get("name_en") or "?", n))
    gaps = [name for name, n in rows if n < 3]
    print("\nGAPS (<3):", ", ".join(gaps) if gaps else "none")
    return rows


def main() -> int:
    data = json.loads(OUT.read_text(encoding="utf-8"))
    office = [r for r in data.get("rulers") or [] if r.get("source") == "wikidata"]
    print("fetching historical rulers…", flush=True)
    hist = historical_rulers_for_country("IR")
    print(f"  historical={len(hist)} office={len(office)}", flush=True)
    data["rulers"] = merge_rulers(hist, office)
    data["counts"] = data.get("counts") or {}
    data["counts"]["rulers"] = len(data["rulers"])
    data["sources"] = list(
        dict.fromkeys(
            (data.get("sources") or [])
            + ["wikidata_dynasties", "wikipedia_monarchs", "wikidata_rulers"]
        )
    )
    text = json.dumps(data, ensure_ascii=False)
    OUT.write_text(text, encoding="utf-8")
    SITE.parent.mkdir(parents=True, exist_ok=True)
    SITE.write_text(text, encoding="utf-8")
    print(f"wrote {OUT.name} rulers={len(data['rulers'])}")
    audit(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
