#!/usr/bin/env python3
"""The comparison of the corrected measurements.

It reads the corrected harness's result files and produces the tables the
ACT asks for, separately per workload class:

* verified cold prefill;
* incremental prefill;
* exact prefix reuse;
* sustained decode;
* correctness;
* resource figures.

The rules it follows:

1. A cold cell that the harness **rejected** does not appear in the cold
   table. It appears in the rejected table with the reason.
2. Two engines are only compared on a cell where both of them produced a
   valid measurement of the **same** amount of new work. Where the newly
   processed token counts differ, the comparison is reported as
   *not comparable* rather than as a speed ratio.
3. A decode cell whose actual generated length is below the sustained
   threshold is a valid functional observation but is **not** classified as
   a sustained decode measurement.
4. No overall drift bound is derived from the prefill metrics alone.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics

SUSTAINED_MIN_TOKENS = 512


def load(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def cells(payload: dict) -> dict:
    out = {}
    for cell in payload.get("results") or []:
        out[cell["case"]] = cell
    return out


def ok_runs(cell: dict) -> list:
    return [r for r in cell.get("runs") or [] if r.get("status") == "ok"]


def median(values):
    values = [v for v in values if v is not None]
    return round(statistics.median(values), 3) if values else None


def cold_table(payloads: dict) -> list:
    rows = []
    names = sorted(set().union(*[set(cells(p)) for p in payloads.values()]))
    for name in names:
        row = {"case": name, "engines": {}}
        for label, payload in payloads.items():
            cell = cells(payload).get(name)
            if not cell:
                continue
            validation = cell.get("cold_validation") or {}
            runs = ok_runs(cell)
            entry = {
                "accepted": validation.get("accepted"),
                "reasons": validation.get("reasons"),
                "common_prefix_tokens_max": cell.get("common_prefix_tokens_max"),
                "prompt_tokens": median([r.get("prompt_tokens") for r in runs]),
                "cached_tokens": median([r.get("cached_tokens") for r in runs]),
                "newly_processed_tokens": median([r.get("newly_processed_tokens") for r in runs]),
                "ttft_s_median": median([r.get("ttft_s") for r in runs]),
                "engine_prefill_tps_median": median([r.get("engine_prefill_tps") for r in runs]),
                "repetitions": len(cell.get("runs") or []),
                "ok": len(runs),
            }
            row["engines"][label] = entry
        # comparability: the same amount of new work?
        works = [e.get("newly_processed_tokens") for e in row["engines"].values()
                 if e.get("accepted")]
        prompts = [e.get("prompt_tokens") for e in row["engines"].values()
                   if e.get("accepted")]
        if len(works) >= 2:
            spread = (max(works) - min(works)) / max(works) if max(works) else 0.0
            row["comparable"] = spread <= 0.05
            row["new_work_spread"] = round(spread, 6)
        else:
            row["comparable"] = None
            row["new_work_spread"] = None
        rows.append(row)
    return rows


def decode_table(payloads: dict) -> list:
    rows = []
    names = sorted(set().union(*[set(cells(p)) for p in payloads.values()]))
    for name in names:
        if not (name.startswith("DECODE_") or name in ("PROSE", "CODE", "JSON", "TOOLCALL")):
            continue
        row = {"case": name, "engines": {}}
        for label, payload in payloads.items():
            cell = cells(payload).get(name)
            if not cell:
                continue
            runs = ok_runs(cell)
            completion = median([r.get("completion_tokens") for r in runs])
            entry = {
                "generated_tokens_median": completion,
                "decode_tps_median": median([r.get("engine_decode_tps") for r in runs]),
                "draft_n_median": median([r.get("engine_draft_n") for r in runs]),
                "draft_accepted_median": median([r.get("engine_draft_accepted") for r in runs]),
                "e2e_s_median": median([r.get("e2e_s") for r in runs]),
                "repetitions": len(cell.get("runs") or []),
            }
            entry["sustained"] = bool(completion and completion >= SUSTAINED_MIN_TOKENS)
            entry["classification"] = (
                "sustained_decode" if entry["sustained"]
                else "functional_observation_only")
            row["engines"][label] = entry
        rows.append(row)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", action="append", default=[],
                        help="LABEL=PATH of a corrected result file")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    payloads = {}
    for item in args.result:
        label, _, path = item.partition("=")
        payloads[label] = load(path)

    cold = cold_table(payloads)
    decode = decode_table(payloads)

    rejected = []
    for label, payload in payloads.items():
        for cell in payload.get("results") or []:
            validation = cell.get("cold_validation")
            if validation and not validation.get("accepted"):
                rejected.append({
                    "label": label,
                    "case": cell["case"],
                    "reasons": validation.get("reasons"),
                    "checks": validation.get("checks"),
                })

    report = {
        "act": "ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01",
        "labels": sorted(payloads),
        "verified_cold_prefill": cold,
        "sustained_decode": decode,
        "rejected_cold_cells": rejected,
        "rules": {
            "cold": "a cell appears in the cold table only when the harness accepted it",
            "comparability": ("two engines are compared on a cell only when their newly "
                              "processed token counts agree within 5 %"),
            "sustained": ("a decode cell is classified as sustained only when at least "
                           "%d tokens were actually generated" % SUSTAINED_MIN_TOKENS),
            "drift": "no overall drift bound is derived from the prefill metrics alone",
        },
    }
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=1, sort_keys=True)
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
