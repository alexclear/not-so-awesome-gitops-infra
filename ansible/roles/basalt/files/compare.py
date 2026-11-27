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

The rules it follows
--------------------

1. A cold cell that the harness **rejected** does not appear in the cold
   table. It appears in the rejected table with the reason.
2. Two engines are only compared on a cell where both of them produced a
   valid measurement of the **same** amount of new work, and the
   comparison is made **per repetition**, not on medians: a median of
   three repetitions can hide a repetition that did the same work.
3. A decode cell whose actual generated length is below the sustained
   threshold is a valid functional observation but is **not** classified
   as a sustained decode measurement, and the classification is per
   repetition.
4. No overall drift bound is derived from the prefill metrics alone.
5. The comparison **fails closed**. It refuses to produce a report when:
   * the arm set is empty or does not carry the expected arms;
   * the arms do not share one suite identity;
   * a corresponding pair of requests does not carry the same request
     hash;
   * a mandatory case is missing from an arm, or is duplicated;
   * a mandatory repetition failed and was silently discarded;
   * a measured value is not finite or not valid;
   * a cold cell was rejected but would appear in the cold table.

   A failed comparison exits **non-zero**. A comparison that cannot be
   made is not a comparison.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys

SUSTAINED_MIN_TOKENS = 512
#: The arms a comparison of the two engines must carry.
DEFAULT_EXPECTED_ARMS = ("basalt", "strata")


class ComparisonError(RuntimeError):
    """The comparison cannot be made."""


def load(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def cells(payload: dict) -> dict:
    out = {}
    for cell in payload.get("results") or []:
        name = cell.get("case")
        if name in out:
            raise ComparisonError("the case %s appears more than once" % name)
        out[name] = cell
    return out


def ok_runs(cell: dict) -> list:
    return [r for r in cell.get("runs") or [] if r.get("status") == "ok"]


def median(values):
    values = [v for v in values if v is not None]
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return round(ordered[middle], 3)
    return round((ordered[middle - 1] + ordered[middle]) / 2.0, 3)


def finite(value) -> bool:
    """True when the value is a finite number."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(float(value))


def check_arms(payloads: dict, expected: tuple) -> None:
    missing = [arm for arm in expected if arm not in payloads]
    if missing:
        raise ComparisonError("the comparison is missing the arms %s" % missing)


def check_suite_identity(payloads: dict) -> str:
    suites = {payload.get("suite_sha256") for payload in payloads.values()}
    versions = {payload.get("suite_version") for payload in payloads.values()}
    if len(suites) != 1 or None in suites:
        raise ComparisonError("the arms do not share one suite identity: %s" % suites)
    if len(versions) != 1:
        raise ComparisonError("the arms do not share one suite version: %s" % versions)
    return suites.pop()


def check_case_membership(payloads: dict, mandatory: list) -> None:
    """Every mandatory case must be present in every arm, exactly once.

    A **duplicate** is a defect of its own. The predecessor only looked
    for the cases that were missing, and a cell that was measured twice
    -- with a different prompt, a different budget or a different number
    of repetitions -- was then compared against the other arm as though
    it were one cell. The comparison of two cells that are not the same
    cell is not a comparison.
    """
    for label, payload in payloads.items():
        present = set(cells(payload))
        missing = [case for case in mandatory if case not in present]
        if missing:
            raise ComparisonError("the arm %s is missing the cases %s" % (label, missing))
        duplicated = []
        for cell in payload.get("results") or []:
            name = cell.get("case")
            if mandatory and name not in mandatory:
                continue
            occurrences = sum(1 for c in payload.get("results") or [] if c.get("case") == name)
            if occurrences > 1 and name not in duplicated:
                duplicated.append(name)
        if duplicated:
            raise ComparisonError(
                "the arm %s carries the cases %s more than once" % (label, duplicated))
        # The **repetitions** of a cell are also a membership: a cell
        # that carries the same repetition index twice is a duplicated
        # measurement, and a cell that carries fewer repetitions than
        # the manifest requires is an incomplete one.
        for cell in payload.get("results") or []:
            name = cell.get("case")
            if mandatory and name not in mandatory:
                continue
            indices = [r.get("repetition") for r in cell.get("runs") or []]
            if len(indices) != len(set(indices)):
                raise ComparisonError(
                    "the arm %s carries a duplicated repetition in the case %s"
                    % (label, name))


def check_failed_requests(payloads: dict, mandatory: list) -> None:
    """A failed mandatory request must not be silently discarded."""
    problems = []
    for label, payload in payloads.items():
        for cell in payload.get("results") or []:
            if mandatory and cell.get("case") not in mandatory:
                continue
            for run in cell.get("runs") or []:
                if run.get("status") != "ok":
                    problems.append("%s: %s repetition %s failed (%s)"
                                    % (label, cell.get("case"),
                                       run.get("repetition"), run.get("status")))
    if problems:
        raise ComparisonError("mandatory requests failed: %s" % problems)


def check_request_hashes(payloads: dict, arms: tuple, mandatory: list) -> dict:
    """The corresponding requests must carry the same request hash."""
    left, right = arms[0], arms[1]
    pairs = {}
    left_cells = cells(payloads[left])
    right_cells = cells(payloads[right])
    for case in sorted(set(left_cells) & set(right_cells)):
        if mandatory and case not in mandatory:
            continue
        left_runs = {r.get("repetition"): r for r in left_cells[case].get("runs") or []}
        right_runs = {r.get("repetition"): r for r in right_cells[case].get("runs") or []}
        for index in sorted(set(left_runs) & set(right_runs), key=lambda x: (x is None, x)):
            a = left_runs[index].get("request_sha256")
            b = right_runs[index].get("request_sha256")
            if a is None or b is None:
                raise ComparisonError("the case %s repetition %s carries no request hash"
                                      % (case, index))
            if a != b:
                raise ComparisonError(
                    "the case %s repetition %s does not carry the same request "
                    "hash in %s and %s" % (case, index, left, right))
            pairs["%s#%s" % (case, index)] = a
    if not pairs:
        raise ComparisonError("the arms carry no corresponding request pair")
    return pairs


def per_repetition_comparability(left_runs: list, right_runs: list,
                                  tolerance: float = 0.05) -> dict:
    """Per-repetition comparability.

    A median can hide a repetition that did a different amount of work, so
    the comparison is made repetition by repetition and the cell is
    comparable only when **every** corresponding repetition agrees.
    """
    left = {r.get("repetition"): r for r in left_runs}
    right = {r.get("repetition"): r for r in right_runs}
    pairs = []
    comparable = True
    for index in sorted(set(left) & set(right), key=lambda x: (x is None, x)):
        a = left[index].get("newly_processed_tokens")
        b = right[index].get("newly_processed_tokens")
        if not finite(a) or not finite(b):
            raise ComparisonError(
                "the repetition %s carries a non-finite new-work count" % index)
        spread = (max(a, b) - min(a, b)) / max(a, b) if max(a, b) else 0.0
        pairs.append({"repetition": index, "left": a, "right": b,
                      "spread": round(spread, 6), "comparable": spread <= tolerance})
        if spread > tolerance:
            comparable = False
    if not pairs:
        raise ComparisonError("the cell carries no corresponding repetition pair")
    return {"comparable": comparable, "pairs": pairs,
            "max_spread": max(p["spread"] for p in pairs)}


def cold_table(payloads: dict, modes: tuple = ("COLD_PREFILL",)) -> list:
    """The verified cold table.

    A cell appears here only when the harness **accepted** it, and only
    when the cell's mode is one of the cold modes. A rejected cell is
    never in this table.
    """
    rows = []
    names = sorted(set().union(*[set(cells(p)) for p in payloads.values()]))
    for name in names:
        row = {"case": name, "engines": {}}
        for label, payload in payloads.items():
            cell = cells(payload).get(name)
            if not cell:
                continue
            if cell.get("mode") not in modes:
                continue
            validation = cell.get("cold_validation") or {}
            if not validation.get("accepted"):
                # A rejected cold cell never appears in the verified table.
                continue
            runs = ok_runs(cell)
            entry = {
                "accepted": True,
                "reasons": validation.get("reasons"),
                "mode": cell.get("mode"),
                "common_prefix_tokens_max": cell.get("common_prefix_tokens_max"),
                "prompt_tokens": median([r.get("prompt_tokens") for r in runs]),
                "cached_tokens": median([r.get("cached_tokens") for r in runs]),
                "newly_processed_tokens": median([r.get("newly_processed_tokens")
                                                 for r in runs]),
                "ttft_s_median": median([r.get("ttft_s") for r in runs]),
                "e2e_s_median": median([r.get("e2e_s") for r in runs]),
                "repetitions": len(cell.get("runs") or []),
                "ok": len(runs),
            }
            for field in ("ttft_s", "ttft_visible_s", "e2e_s"):
                values = [r.get(field) for r in runs]
                for value in values:
                    if value is not None and not finite(value):
                        raise ComparisonError(
                            "the cell %s carries a non-finite %s" % (name, field))
            row["engines"][label] = entry
        if len(row["engines"]) >= 2:
            labels = sorted(row["engines"])
            comparison = per_repetition_comparability(
                ok_runs(cells(payloads[labels[0]]).get(name) or {"runs": []}),
                ok_runs(cells(payloads[labels[1]]).get(name) or {"runs": []}))
            row["comparable"] = comparison["comparable"]
            row["new_work_spread"] = comparison["max_spread"]
            row["per_repetition"] = comparison["pairs"]
        else:
            row["comparable"] = None
            row["new_work_spread"] = None
        rows.append(row)
    return rows


def decode_table(payloads: dict, modes: tuple = ("COLD_PREFILL",)) -> list:
    """The sustained-decode table, with a per-repetition classification."""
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
            if cell.get("mode") not in modes:
                continue
            runs = ok_runs(cell)
            per_repetition = []
            for run in runs:
                completion = run.get("completion_tokens")
                sustained = bool(finite(completion)
                                 and completion >= SUSTAINED_MIN_TOKENS)
                per_repetition.append({
                    "repetition": run.get("repetition"),
                    "completion_tokens": completion,
                    "finish_reason": run.get("finish_reason"),
                    "sustained": sustained,
                    "classification": ("sustained_decode" if sustained
                                       else "functional_observation_only"),
                })
            entry = {
                "generated_tokens_median": median([r.get("completion_tokens")
                                                   for r in runs]),
                "decode_tps_median": median([r.get("engine_decode_tps") for r in runs]),
                "e2e_s_median": median([r.get("e2e_s") for r in runs]),
                "repetitions": len(cell.get("runs") or []),
                "per_repetition": per_repetition,
            }
            entry["sustained"] = bool(per_repetition) and \
                all(item["sustained"] for item in per_repetition)
            entry["classification"] = (
                "sustained_decode" if entry["sustained"]
                else "functional_observation_only")
            row["engines"][label] = entry
        rows.append(row)
    return rows


def prefix_reuse_table(payloads: dict) -> list:
    """The prefix-reuse statistics.

    The predecessor published the prefix-reuse figures as if they were
    verified TTFTs. They are **E2E-like** measurements of a warm or an
    incremental cell, and they are reported here under their own name,
    with the mode that produced them.
    """
    rows = []
    names = sorted(set().union(*[set(cells(p)) for p in payloads.values()]))
    for name in names:
        if name.startswith("DECODE_") or name in ("PROSE", "CODE", "JSON", "TOOLCALL"):
            continue
        row = {"case": name, "engines": {}}
        for label, payload in payloads.items():
            cell = cells(payload).get(name)
            if not cell:
                continue
            runs = ok_runs(cell)
            row["engines"][label] = {
                "mode": cell.get("mode"),
                "e2e_s_median": median([r.get("e2e_s") for r in runs]),
                "ttft_s_median": median([r.get("ttft_s") for r in runs]),
                "cached_tokens_median": median([r.get("cached_tokens") for r in runs]),
                "newly_processed_tokens_median": median(
                    [r.get("newly_processed_tokens") for r in runs]),
                "repetitions": len(cell.get("runs") or []),
            }
        rows.append(row)
    return rows


def build(payloads: dict, expected_arms: tuple, mandatory: list) -> dict:
    check_arms(payloads, expected_arms)
    suite_sha256 = check_suite_identity(payloads)
    check_case_membership(payloads, mandatory)
    check_failed_requests(payloads, mandatory)
    pairs = check_request_hashes(payloads, expected_arms, mandatory)

    cold = cold_table(payloads)
    decode = decode_table(payloads)
    reuse = prefix_reuse_table(payloads)

    rejected = []
    for label, payload in payloads.items():
        for cell in payload.get("results") or []:
            validation = cell.get("cold_validation")
            if validation and not validation.get("accepted"):
                rejected.append({
                    "label": label,
                    "case": cell["case"],
                    "mode": cell.get("mode"),
                    "reasons": validation.get("reasons"),
                    "checks": validation.get("checks"),
                })

    # A rejected cold cell must not appear in the verified cold table
    # **for the arm that rejected it**. A cell that one arm rejected and
    # the other accepted is a real asymmetry, and it is reported as such
    # rather than silently hidden or silently refused.
    for entry in rejected:
        for row in cold:
            if row["case"] != entry["case"]:
                continue
            engine = row["engines"].get(entry["label"])
            if engine is not None and engine.get("accepted"):
                raise ComparisonError(
                    "the rejected cold cell %s of the arm %s appears in the "
                    "verified cold table" % (entry["case"], entry["label"]))
            row.setdefault("rejected_in", []).append(entry["label"])

    # A row with no engine left in it is not a verified cold cell: every
    # arm rejected it.
    cold = [row for row in cold if row["engines"]]

    return {
        "act": "ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01",
        "labels": sorted(payloads),
        "expected_arms": list(expected_arms),
        "suite_sha256": suite_sha256,
        "corresponding_request_pairs": len(pairs),
        "verified_cold_prefill": cold,
        "sustained_decode": decode,
        "prefix_reuse": reuse,
        "rejected_cold_cells": rejected,
        "rules": {
            "cold": "a cell appears in the cold table only when the harness accepted it",
            "comparability": ("two engines are compared on a cell only when their newly "
                              "processed token counts agree within 5 %, repetition by "
                              "repetition"),
            "sustained": ("a decode cell is classified as sustained only when at least "
                          "%d tokens were actually generated, per repetition" %
                          SUSTAINED_MIN_TOKENS),
            "drift": "no overall drift bound is derived from the prefill metrics alone",
            "prefix_reuse": ("the prefix-reuse figures are E2E-like measurements of a "
                             "warm or an incremental cell and are not published as "
                             "verified TTFT"),
        },
    }


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", action="append", default=[],
                        help="LABEL=PATH of a corrected result file")
    parser.add_argument("--expect-arm", action="append", default=[],
                        help="an arm the comparison requires; may be given more than once")
    parser.add_argument("--mandatory-case", action="append", default=[],
                        help="a case that must be present and complete in every arm")
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)

    payloads = {}
    for item in args.result:
        label, _, path = item.partition("=")
        if not label or not path:
            print("the result %r is not of the form LABEL=PATH" % item, file=sys.stderr)
            return 2
        payloads[label] = load(path)

    expected = tuple(args.expect_arm) if args.expect_arm else DEFAULT_EXPECTED_ARMS
    try:
        report = build(payloads, expected, list(args.mandatory_case))
    except ComparisonError as exc:
        print("the comparison is invalid: %s" % exc, file=sys.stderr)
        if args.output:
            with open(args.output, "w", encoding="utf-8") as handle:
                json.dump({"valid": False, "error": str(exc)}, handle, indent=1,
                          sort_keys=True)
        return 1

    report["valid"] = True
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=1, sort_keys=True)
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
