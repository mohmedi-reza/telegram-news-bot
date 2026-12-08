#!/usr/bin/env python3
"""Pre-build static country history JSON for GitHub Pages (no live API)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.history.service import get_country_history

OUT = ROOT / "miniapp" / "public" / "data" / "history"

# Keep in sync with HISTORY_SEED in miniapp/public/assets/app.js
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--isos", nargs="*", default=DEFAULT_ISOS)
    ap.add_argument(
        "--texts",
        action="store_true",
        default=True,
        help="Include Wikipedia section extracts (default: on)",
    )
    ap.add_argument("--no-texts", action="store_true", help="Skip section body extracts")
    ap.add_argument("--only", nargs="*", help="Subset of ISOs")
    args = ap.parse_args()
    isos = [x.strip().upper() for x in (args.only or args.isos) if x.strip()]
    OUT.mkdir(parents=True, exist_ok=True)

    ok = 0
    for iso in isos:
        print(f"→ {iso} …", flush=True)
        try:
            want_texts = bool(args.texts) and not bool(args.no_texts)
            data = get_country_history(
                iso,
                lang="fa",
                include_section_texts=want_texts,
                enrich_polity_labels=False,
                use_cache=False,
                rulers_limit=120,
                polities_limit=300,
            )
            path = OUT / f"{iso}.json"
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            c = data.get("counts") or {}
            print(
                f"  wrote {path.name} polities={c.get('polities')} "
                f"rulers={c.get('rulers')} periods={c.get('periods')} "
                f"errors={data.get('errors')}",
                flush=True,
            )
            ok += 1
        except Exception as exc:
            print(f"  FAIL {iso}: {exc}", flush=True)
    print(f"done {ok}/{len(isos)} → {OUT}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
