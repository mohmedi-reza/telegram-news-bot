#!/usr/bin/env python3
"""Batch-enrich historical rulers for every seeded country history JSON.

Uses dynasty maps (IR) + curated/auto Wikipedia monarch lists for all ISOs.
Keeps existing Wikidata office holders; only refreshes historical lists.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.history.monarchs import historical_rulers_for_country, merge_rulers

OUT = ROOT / "miniapp" / "public" / "data" / "history"
SITE = ROOT / "_site" / "data" / "history"

# Keep in sync with scripts/sync_history.py DEFAULT_ISOS
DEFAULT_ISOS = [
    "IR",
    "US",
    "RU",
    "CN",
    "IL",
    "PS",
    "SA",
    "TR",
    "IQ",
    "SY",
    "LB",
    "YE",
    "AF",
    "PK",
    "EG",
    "AE",
    "QA",
    "GB",
    "FR",
    "DE",
    "JP",
    "IN",
    "UA",
]


def _enrich_one(iso: str, *, skip_ir_hist_refetch: bool = False) -> dict:
    path = OUT / f"{iso}.json"
    if not path.exists():
        raise FileNotFoundError(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    country = data.get("country") or {}
    office = [r for r in (data.get("rulers") or []) if r.get("source") == "wikidata"]
    existing_hist = [
        r
        for r in (data.get("rulers") or [])
        if r.get("source") in ("wikidata_dynasty", "wikipedia_list")
    ]

    if skip_ir_hist_refetch and iso == "IR" and len(existing_hist) >= 200:
        hist = existing_hist
        print(f"  keep IR historical={len(hist)}", flush=True)
    else:
        print(f"  fetching historical lists…", flush=True)
        hist = historical_rulers_for_country(
            iso,
            name_en=country.get("name_en"),
            name_fa=country.get("name_fa"),
        )
        print(f"  historical={len(hist)} office={len(office)}", flush=True)

    data["rulers"] = merge_rulers(hist, office)
    data["counts"] = data.get("counts") or {}
    data["counts"]["rulers"] = len(data["rulers"])
    data["sources"] = list(
        dict.fromkeys(
            (data.get("sources") or [])
            + (
                ["wikidata_dynasties"]
                if any(r.get("source") == "wikidata_dynasty" for r in hist)
                else []
            )
            + (
                ["wikipedia_monarchs"]
                if any(r.get("source") == "wikipedia_list" for r in hist)
                else []
            )
            + (["wikidata_rulers"] if office else [])
        )
    )
    text = json.dumps(data, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")
    SITE.mkdir(parents=True, exist_ok=True)
    (SITE / f"{iso}.json").write_text(text, encoding="utf-8")
    return {
        "iso": iso,
        "rulers": len(data["rulers"]),
        "historical": len(hist),
        "office": len(office),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", help="Subset of ISOs")
    ap.add_argument(
        "--skip-ir-refetch",
        action="store_true",
        help="Reuse existing IR historical rows (faster)",
    )
    args = ap.parse_args()
    isos = [x.strip().upper() for x in (args.only or DEFAULT_ISOS) if x.strip()]
    if "UK" in isos:
        isos = [("GB" if x == "UK" else x) for x in isos]

    ok = 0
    summary: list[dict] = []
    for iso in isos:
        print(f"→ {iso}", flush=True)
        try:
            row = _enrich_one(iso, skip_ir_hist_refetch=bool(args.skip_ir_refetch))
            summary.append(row)
            print(
                f"  wrote {iso}.json rulers={row['rulers']} "
                f"(hist={row['historical']} office={row['office']})",
                flush=True,
            )
            ok += 1
        except Exception as exc:
            print(f"  FAIL {iso}: {exc}", flush=True)

    print("\n=== summary ===")
    for row in summary:
        print(
            f"{row['iso']:4} rulers={row['rulers']:4} "
            f"hist={row['historical']:4} office={row['office']:3}"
        )
    print(f"done {ok}/{len(isos)}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
