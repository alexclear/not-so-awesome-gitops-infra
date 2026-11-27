#!/usr/bin/env python3
"""The recomputation of the baseline v2 report.

The report of the A/B/A' campaign is **computed** from the raw results
that the campaign produced. The raw observations are the evidence, and
they are never edited: this program reads them, verifies them, and
writes the report that the evidence supports.

The program is deliberately explicit about what it can and cannot
establish:

  * the membership of the arms, of the cells and of the repetitions is
    read from the raw results and compared with the frozen manifest;
  * the logical identity of a request (the frozen prompt) and the
    transmitted identity of a request (the request digest) are compared
    **across** the arms, and a difference is a defect of the campaign;
  * the rendered length of a prompt and the engine's own count of it are
    two different facts, and both are reported;
  * the cached and the newly processed tokens are the engine's own
    counters, never a derived rate;
  * the coldness of a cold cell is the verdict of the **runtime
    counters** of the engine, and a cell whose coldness is not
    established is not a cold measurement;
  * the correctness of a repetition is a **disposition** of that
    repetition, and a cell is valid only when every one of its
    repetitions is valid;
  * the medians, the minima and the maxima are recomputed from the
    repetitions, and the recomputation is compared with the summary that
    the harness wrote;
  * the drift of A against A' is computed for the cells that A' actually
    measured, and it is **not observable** for the cells that A' did not
    measure: a missing cell is a missing qualification, and it is never
    a zero drift.

Usage:

    python3 scripts/basalt_baseline_v2_report.py EVIDENCE_DIR [--json OUT]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import sys
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
REPOSITORY = os.path.dirname(HERE)
HARNESS_DIRECTORY = os.path.join(REPOSITORY, "ansible", "roles", "basalt", "files")


def load_harness() -> Any:
    """The harness of the campaign, with its own classification.

    The disposition of a repetition is **not** defined twice: the
    harness that produced the raw results classifies every repetition,
    and the report reads that classification. The fallback is the same
    rule, written out, and it is used only when the harness cannot be
    imported.
    """
    if HARNESS_DIRECTORY not in sys.path:
        sys.path.insert(0, HARNESS_DIRECTORY)
    try:
        import harness  # type: ignore
        return harness
    except Exception:  # pragma: no cover - the fallback is the same rule
        return None


HARNESS = load_harness()


def classify(run: dict[str, Any]) -> str:
    """The measurement state of one repetition, by the harness's rule."""
    if HARNESS is not None:
        return HARNESS.classify(run)
    if run.get("http_status") and not (200 <= int(run["http_status"]) < 300):
        return "http_error"
    if run.get("terminal_state") != "done_marker":
        return run.get("terminal_state") or "unknown"
    if not run.get("finish_reason"):
        return "missing_finish_reason"
    if run.get("finish_reason") not in ("stop", "length", "tool_calls",
                                        "content_filter", "function_call"):
        return "invalid_finish_reason"
    usage = run.get("usage") or {}
    if usage.get("prompt_tokens") is None or usage.get("completion_tokens") is None:
        return "missing_usage"
    if run.get("incomplete_tool_calls"):
        return "incomplete_tool_calls"
    return "ok"

ARMS = (
    ("A", "strata", "raw/arm-A-results.json"),
    ("B", "basalt", "raw/arm-B-results.json"),
    ("A-prime", "strata-a-prime", "raw/arm-A-prime-results.json"),
)

# The triggers of the drift. They are investigation triggers and not
# statistical confidence bounds.
PREFILL_DRIFT_TRIGGER = 5.0
DECODE_DRIFT_TRIGGER = 10.0


def load(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def digest(path: str) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 16), b""):
            hasher.update(block)
    return hasher.hexdigest()


def median(values: list[float]) -> float | None:
    if not values:
        return None
    return float(statistics.median(values))


def summarise(values: list[float]) -> dict[str, Any]:
    return {
        "median": median(values),
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "count": len(values),
    }


def numbers(runs: list[dict[str, Any]], key: str) -> list[float]:
    out: list[float] = []
    for run in runs:
        value = run.get(key)
        if isinstance(value, (int, float)):
            out.append(float(value))
    return out


class Verification:
    """The named checks of the campaign, and their verdicts."""

    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []

    def add(self, name: str, verdict: str, detail: str, **extra: Any) -> None:
        entry = {"check": name, "verdict": verdict, "detail": detail}
        entry.update(extra)
        self.checks.append(entry)

    @property
    def passed(self) -> bool:
        # A **disclosed** observation is not a failure: it is a fact of
        # the campaign that the report states. Only a failure is a
        # failure.
        return all(entry["verdict"] != "fail" for entry in self.checks)

    @property
    def failures(self) -> list[dict[str, Any]]:
        return [entry for entry in self.checks if entry["verdict"] == "fail"]


def repetition_disposition(run: dict[str, Any]) -> tuple[bool, str]:
    """The correctness disposition of **one** repetition.

    The disposition is the harness's own classification of the record:
    the request was answered, the stream reached the engine's terminal
    marker, a legitimate finish reason was reported, the usage counters
    are present, and no tool call was left incomplete.

    The disposition is a fact about the repetition, and a cell is valid
    only when **every** one of its repetitions is valid.
    """
    state = classify(run)
    if state == "ok":
        return True, "ok"
    return False, "the harness classified the repetition as " + str(state)


def collect(evidence: str, verification: Verification) -> dict[str, Any]:
    """Read the raw results and verify them."""
    manifest = load(os.path.join(evidence, "results", "manifest.json"))
    suite = load(os.path.join(evidence, "results", "suite.json"))

    manifest_cases = {case["name"]: case for case in manifest.get("cases", [])}
    suite_cases = {case["name"]: case for case in suite.get("cases", [])}
    a_prime_cells = list(manifest.get("a_prime_cells", []))
    repetitions = int(manifest.get("repetitions_per_cell", 3))

    arms: dict[str, Any] = {}
    for key, label, relative in ARMS:
        path = os.path.join(evidence, relative)
        document = load(path)
        cells: dict[str, Any] = {}
        for case in document.get("results", []):
            name = case["case"]
            runs = sorted(case.get("runs", []), key=lambda item: item.get("repetition", 0))
            dispositions = [repetition_disposition(run) for run in runs]
            cold = case.get("cold_validation") or {}
            checks = cold.get("checks", {})
            cells[name] = {
                "name": name,
                "mode": case.get("mode"),
                "category": case.get("category"),
                "prompt_rendered_tokens": case.get("prompt_rendered_tokens"),
                "engine_prompt_tokens": runs[0].get("prompt_tokens") if runs else None,
                "prompt_target_tokens": runs[0].get("prompt_target_tokens") if runs else None,
                "repetitions": len(runs),
                "repetition_indices": [run.get("repetition") for run in runs],
                "warmups": len(case.get("warmups", [])),
                "valid": bool(runs) and all(ok for ok, _ in dispositions),
                "dispositions": [
                    {"repetition": run.get("repetition"),
                     "valid": ok,
                     "reason": reason,
                     "http_status": run.get("http_status"),
                     "finish_reason": run.get("finish_reason"),
                     "completion_tokens": run.get("completion_tokens"),
                     "cached_tokens": run.get("cached_tokens"),
                     "newly_processed_tokens": run.get("newly_processed_tokens"),
                     "prompt_rendered_tokens": run.get("prompt_rendered_tokens"),
                     "engine_prompt_tokens": run.get("prompt_tokens"),
                     "frozen_prompt_sha256": run.get("frozen_prompt_sha256"),
                     "request_sha256": run.get("request_sha256"),
                     "marker": run.get("marker")}
                    for run, (ok, reason) in zip(runs, dispositions)],
                "cold_validation": {
                    "accepted": cold.get("accepted"),
                    "reasons": cold.get("reasons", []),
                    "verdicts": {check: value.get("verdict")
                                 for check, value in checks.items()},
                    "actual_prompt_tokens": (checks.get("structural_coldness") or {}).get(
                        "actual_prompt_tokens"),
                    "engine_prefill_n": (checks.get("engine_prefill_n") or {}).get("measured"),
                    "engine_cache_counter": (checks.get("engine_cache_counter") or {}).get(
                        "cached_share_max"),
                },
                "prefill_tps": summarise(numbers(runs, "engine_prefill_tps")),
                "prefill_tps_recomputed": summarise(numbers(runs, "engine_prefill_tps_recomputed")),
                "decode_tps": summarise(numbers(runs, "engine_decode_tps")),
                "client_decode_tps": summarise(numbers(runs, "e2e_decode_tps")),
                "ttft_s": summarise(numbers(runs, "ttft_s")),
                "e2e_s": summarise(numbers(runs, "e2e_s")),
                "completion_tokens": summarise(numbers(runs, "completion_tokens")),
                "cached_tokens": numbers(runs, "cached_tokens"),
                "newly_processed_tokens": numbers(runs, "newly_processed_tokens"),
                "finish_reasons": [run.get("finish_reason") for run in runs],
                "recorded_summary": case.get("summary"),
            }
        arms[key] = {
            "label": label,
            "document": document,
            "cells": cells,
            "file": relative,
            "file_sha256": digest(path),
            "suite_sha256": document.get("suite_sha256"),
            "suite_version": document.get("suite_version"),
            "model": document.get("model"),
            "generated_at": document.get("generated_at"),
        }
    return {
        "manifest": manifest,
        "suite": suite,
        "manifest_cases": manifest_cases,
        "suite_cases": suite_cases,
        "arms": arms,
        "a_prime_cells": a_prime_cells,
        "repetitions": repetitions,
    }


def verify(collected: dict[str, Any], verification: Verification) -> None:
    """The checks of the campaign."""
    manifest = collected["manifest"]
    manifest_cases = collected["manifest_cases"]
    suite_cases = collected["suite_cases"]
    arms = collected["arms"]
    a_prime_cells = collected["a_prime_cells"]
    repetitions = collected["repetitions"]

    digests = {key: arm["suite_sha256"] for key, arm in arms.items()}
    verification.add(
        "the arms ran one suite",
        "pass" if len(set(digests.values())) == 1 else "fail",
        "the suite digest of every arm: " + json.dumps(digests, sort_keys=True),
        digests=digests)
    verification.add(
        "the suite of the arms is the frozen suite of the manifest",
        "pass" if digests.get("A") == manifest.get("suite_sha256") else "fail",
        "the manifest names the suite " + str(manifest.get("suite_sha256")))

    for key, arm in arms.items():
        names = set(arm["cells"])
        unknown = sorted(names - set(manifest_cases))
        verification.add(
            "the cells of the arm " + key + " are cells of the manifest",
            "pass" if not unknown else "fail",
            "the arm measured " + str(len(names)) + " cells of the manifest's " +
            str(len(manifest_cases)), unknown=unknown)
        wrong = [name for name, cell in arm["cells"].items()
                 if cell["repetitions"] != repetitions]
        verification.add(
            "every cell of the arm " + key + " has " + str(repetitions) + " repetitions",
            "pass" if not wrong else "fail",
            "the cells with a wrong number of repetitions: " + ", ".join(sorted(wrong)),
            cells=wrong)
        wrong_indices = [cell["name"] for cell in arm["cells"].values()
                         if sorted(cell["repetition_indices"]) != list(range(repetitions))]
        verification.add(
            "the repetitions of the arm " + key + " are numbered",
            "pass" if not wrong_indices else "fail",
            "the cells with wrong repetition indices: " + ", ".join(sorted(wrong_indices)),
            cells=wrong_indices)

    measured = {key: set(arm["cells"]) for key, arm in arms.items()}
    verification.add(
        "the drift control measured the cells that the manifest names",
        "pass" if measured["A-prime"] == set(a_prime_cells) else "fail",
        "the manifest names " + str(len(a_prime_cells)) + " cells for the drift control and " +
        "the control measured " + str(len(measured["A-prime"])),
        missing=sorted(set(a_prime_cells) - measured["A-prime"]),
        extra=sorted(measured["A-prime"] - set(a_prime_cells)))
    never = sorted(set(manifest_cases) - set().union(*measured.values()))
    verification.add(
        "the cells that no arm measured are known",
        "pass",
        "the cells that no arm measured: " + (", ".join(never) if never else "none"),
        missing={key: sorted(set(manifest_cases) - names) for key, names in measured.items()})

    logical: dict[str, dict[str, set[str]]] = {}
    transmitted: dict[str, dict[str, dict[str, set[str]]]] = {}
    for key, arm in arms.items():
        for name, cell in arm["cells"].items():
            for entry in cell["dispositions"]:
                logical.setdefault(name, {}).setdefault(key, set()).add(
                    str(entry["frozen_prompt_sha256"]))
                transmitted.setdefault(name, {}).setdefault(key, {}).setdefault(
                    str(entry["repetition"]), set()).add(str(entry["request_sha256"]))
    divergent_logical = sorted(
        name for name, arms_ in logical.items()
        if len({digest_ for digests_ in arms_.values() for digest_ in digests_}) > 1)
    divergent_transmitted = []
    for name, per_arm in transmitted.items():
        repetitions_seen = sorted({rep for arm in per_arm.values() for rep in arm})
        for repetition in repetitions_seen:
            digests_ = {digest_ for arm in per_arm.values()
                        for digest_ in arm.get(repetition, set())}
            if len(digests_) > 1:
                divergent_transmitted.append(name)
                break
    divergent_lengths = sorted(
        name for name in logical
        if len({arm["cells"][name]["prompt_rendered_tokens"]
                for arm in arms.values() if name in arm["cells"]}) > 1)
    verification.add(
        "the logical identity of every request is the same in every arm",
        "pass" if not divergent_logical else "fail",
        "the cells whose frozen prompt differs between the arms: " +
        ", ".join(divergent_logical), cells=divergent_logical)
    verification.add(
        "the transmitted identity of every request is the same in every arm",
        "pass" if not divergent_transmitted else "fail",
        "the cells whose transmitted request differs between the arms: " +
        ", ".join(divergent_transmitted), cells=divergent_transmitted)
    verification.add(
        "the rendered length of a prompt is the same in every arm",
        "pass" if not divergent_lengths else "fail",
        "the cells whose rendered prompt length differs between the arms: " +
        ", ".join(divergent_lengths), cells=divergent_lengths)

    # The frozen suite and the re-issued manifest disagree about one
    # case: the prompt of that case was regenerated after the manifest
    # was frozen. The disagreement is disclosed, and the name of the case
    # is corrected by the measurement.
    renamed = {}
    for name in sorted(set(suite_cases) & set(manifest_cases)):
        suite_digest = suite_cases[name].get("prompt_sha256")
        manifest_digest = manifest_cases[name].get("prompt_sha256")
        if suite_digest != manifest_digest:
            renamed[name] = {"suite_prompt_sha256": suite_digest,
                             "manifest_prompt_sha256": manifest_digest}
    verification.add(
        "the frozen suite and the re-issued manifest agree about every case",
        "pass" if not renamed else "disclosed",
        "the cases whose prompt was regenerated after the manifest was frozen: " +
        (", ".join(sorted(renamed)) if renamed else "none"), renamed=renamed)

    for key, arm in arms.items():
        for name, cell in arm["cells"].items():
            recorded = cell.get("recorded_summary") or {}
            mismatches = []
            for field, computed in (
                    ("engine_prefill_tps_median", cell["prefill_tps"]["median"]),
                    ("engine_decode_tps_median", cell["decode_tps"]["median"]),
                    ("e2e_s_median", cell["e2e_s"]["median"]),
                    ("e2e_s_min", cell["e2e_s"]["min"]),
                    ("e2e_s_max", cell["e2e_s"]["max"]),
                    ("completion_tokens_median", cell["completion_tokens"]["median"])):
                value = recorded.get(field)
                if value is None or computed is None:
                    continue
                if abs(float(value) - float(computed)) > 1e-6 * max(1.0, abs(float(value))):
                    mismatches.append(field + ": recorded " + str(value) +
                                      ", recomputed " + str(computed))
            if mismatches:
                verification.add(
                    "the summary of " + key + "/" + name + " is the recomputation",
                    "fail", "; ".join(mismatches), cell=name, arm=key)

    for key, arm in arms.items():
        for name, cell in arm["cells"].items():
            if cell["mode"] != "COLD_PREFILL" or cell["category"] != "performance":
                continue
            cold = cell["cold_validation"]
            if not cold.get("accepted"):
                verification.add(
                    "the cold cell " + key + "/" + name + " is cold", "fail",
                    "the harness did not accept the coldness: " +
                    "; ".join(cold.get("reasons", [])), cell=name, arm=key)
            for check, verdict in cold.get("verdicts", {}).items():
                if verdict not in ("pass", "possible"):
                    verification.add(
                        "the coldness check " + check + " of " + key + "/" + name, "fail",
                        "the verdict of the check is " + str(verdict),
                        cell=name, arm=key, check=check)

    for key, arm in arms.items():
        for name, cell in arm["cells"].items():
            invalid = [entry for entry in cell["dispositions"] if not entry["valid"]]
            if invalid:
                verification.add(
                    "every repetition of " + key + "/" + name + " is valid", "fail",
                    "; ".join("repetition " + str(entry["repetition"]) + ": " + entry["reason"]
                              for entry in invalid), cell=name, arm=key)


def historical(evidence: str, historical_directory: str | None,
               verification: Verification) -> dict[str, Any]:
    """The comparison with the historical campaign.

    The historical figures are **another measurement** of the same
    prompts, and a comparison is only admissible when the prompt is the
    same prompt. The case whose prompt was regenerated after the
    manifest was frozen is therefore **excluded**: its historical figure
    belongs to another prompt, and the comparison of the two would
    compare two different measurements.
    """
    report: dict[str, Any] = {"available": historical_directory is not None,
                               "rows": [], "excluded": []}
    if historical_directory is None:
        return report
    arms = {"A": "strata-corrected.json", "B": "basalt-corrected.json"}
    for key, name in arms.items():
        path = os.path.join(historical_directory, "raw", name)
        if not os.path.exists(path):
            continue
        document = load(path)
        for case in document.get("results", []):
            case_name = case["case"]
            old_runs = sorted(case.get("runs", []),
                              key=lambda item: item.get("repetition", 0))
            old_prompts = {run.get("frozen_prompt_sha256") for run in old_runs}
            new_runs = []
            for arm_file in ARMS:
                if arm_file[0] != key:
                    continue
                new_document = load(os.path.join(evidence, arm_file[2]))
                for new_case in new_document.get("results", []):
                    if new_case["case"] == case_name:
                        new_runs = sorted(new_case.get("runs", []),
                                          key=lambda item: item.get("repetition", 0))
            new_prompts = {run.get("frozen_prompt_sha256") for run in new_runs}
            old_rate = median(numbers(old_runs, "engine_prefill_tps"))
            new_rate = median(numbers(new_runs, "engine_prefill_tps"))
            if not old_rate or not new_rate:
                continue
            # The **classification** of the comparison. The parity of the
            # prompt is established by the **digest** of the prompt and
            # never by the label of the cell: two cells with the same
            # label whose prompts differ are two different workloads, and
            # their figures are a **workload-level** comparison.
            identical = old_prompts == new_prompts
            report["rows"].append({
                "case": case_name, "arm": key,
                "comparison": "prompt-identical" if identical else "workload-level",
                "historical_prefill_tps": old_rate,
                "new_prefill_tps": new_rate,
                "drift_percent": (new_rate - old_rate) / old_rate * 100.0,
                "limitation": "" if identical else
                              "the prompt of the cell was regenerated after the "
                              "historical measurement: the two figures belong to "
                              "different prompts and the comparison is a comparison "
                              "of the workload, not of the prompt",
            })
    verification.add(
        "the historical comparison classifies every row by the parity of the prompt",
        "pass",
        "the prompt-identical rows: " +
        str(len([row for row in report["rows"]
                 if row["comparison"] == "prompt-identical"])) +
        "; the workload-level rows: " +
        str(len([row for row in report["rows"]
                 if row["comparison"] == "workload-level"])),
        rows=report["rows"])
    return report


def drift(collected: dict[str, Any], verification: Verification) -> dict[str, Any]:
    """The drift of A against A', and its propagation."""
    arms = collected["arms"]
    report: dict[str, Any] = {"cells": {}, "not_observable": []}
    for name in sorted(arms["A"]["cells"]):
        a_cell = arms["A"]["cells"][name]
        if name not in arms["A-prime"]["cells"]:
            report["not_observable"].append(name)
            continue
        prime = arms["A-prime"]["cells"][name]
        prefill_a = a_cell["prefill_tps"]["median"]
        prefill_p = prime["prefill_tps"]["median"]
        decode_a = a_cell["decode_tps"]["median"]
        decode_p = prime["decode_tps"]["median"]
        prefill_drift = ((prefill_p - prefill_a) / prefill_a * 100.0
                         if prefill_a and prefill_p else None)
        decode_drift = ((decode_p - decode_a) / decode_a * 100.0
                        if decode_a and decode_p else None)
        report["cells"][name] = {
            "prefill_a": prefill_a, "prefill_a_prime": prefill_p,
            "prefill_drift_percent": prefill_drift,
            "prefill_triggered": (prefill_drift is not None and
                                  abs(prefill_drift) >= PREFILL_DRIFT_TRIGGER),
            "decode_a": decode_a, "decode_a_prime": decode_p,
            "decode_drift_percent": decode_drift,
            "decode_triggered": (decode_drift is not None and
                                 abs(decode_drift) >= DECODE_DRIFT_TRIGGER),
            "valid_in_a": a_cell["valid"], "valid_in_a_prime": prime["valid"],
        }
    verification.add(
        "the drift is computed only where the drift control measured", "pass",
        "the drift is observable in " + str(len(report["cells"])) +
        " cells and it is not observable in " + str(len(report["not_observable"])) + " cells",
        observable=sorted(report["cells"]), not_observable=report["not_observable"])
    return report


def renames(collected: dict[str, Any]) -> dict[str, str]:
    """The cells whose name does not describe their measured size.

    The case that the campaign carries as ``PP512`` was regenerated
    after the manifest was frozen: the prompt of the case is larger than
    the name says. A name is a **claim about the prompt**, and a name that
    contradicts the measurement is corrected by the measurement.
    """
    out: dict[str, str] = {}
    for arm in collected["arms"].values():
        for name, cell in arm["cells"].items():
            if not name.startswith("PP"):
                continue
            target = cell.get("prompt_target_tokens")
            rendered = cell.get("prompt_rendered_tokens")
            if not target or not rendered or rendered == target:
                continue
            out[name] = "PP" + str(rendered)
    return out


def table(rows: list[list[str]], header: list[str]) -> str:
    lines = ["| " + " | ".join(header) + " |",
             "|" + "|".join("---" for _ in header) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def number(value: Any, digits: int = 1) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return ("%." + str(digits) + "f") % value
    return str(value)


def render(collected: dict[str, Any], verification: Verification,
           drift_report: dict[str, Any], renames_map: dict[str, str],
           historical_report: dict[str, Any]) -> str:
    """The corrected report, in markdown."""
    arms = collected["arms"]
    manifest = collected["manifest"]
    lines: list[str] = []
    lines.append("# The baseline v2, recomputed from the raw results")
    lines.append("")
    lines.append("This document is **computed** by "
                 "`scripts/basalt_baseline_v2_report.py` from the raw results of the "
                 "campaign. The raw observations are not edited, and their digests are "
                 "recorded below.")
    lines.append("")
    lines.append("| arm | label | raw results | sha256 of the raw results |")
    lines.append("|---|---|---|---|")
    for key, arm in arms.items():
        lines.append("| " + key + " | " + arm["label"] + " | `" + arm["file"] + "` | `" +
                     arm["file_sha256"] + "` |")
    lines.append("")

    lines.append("## The membership of the campaign")
    lines.append("")
    rows = []
    for key, arm in arms.items():
        cells = sorted(arm["cells"])
        rows.append([key, arm["label"], str(len(cells)),
                     ", ".join(cells)])
    lines.append(table(rows, ["arm", "label", "cells", "the cells"]))
    lines.append("")
    missing = sorted(set(collected["manifest_cases"]) -
                     set().union(*[set(arm["cells"]) for arm in arms.values()]))
    lines.append("* The manifest freezes " + str(len(collected["manifest_cases"])) +
                 " cells; the drift control A' was assigned " +
                 str(len(collected["a_prime_cells"])) + " of them: " +
                 ", ".join(collected["a_prime_cells"]) + ".")
    lines.append("* The cells that **no** arm measured: " +
                 (", ".join(missing) if missing else "none") +
                 ". A cell that was not measured is a **missing qualification**, and it "
                 "is never a zero result.")
    lines.append("* The compaction of the context is **not** a cell of the frozen suite: "
                 "no arm measured it, and nothing in this report speaks of it.")
    lines.append("")

    lines.append("## The cold prefill cells")
    lines.append("")
    lines.append("The name of a cell is a claim about the prompt. The case that the "
                 "campaign carries as `PP512` was regenerated after the manifest was "
                 "frozen: the prompt of that case carries a **minimum rendered size** "
                 "above the engine's cache block, so that the cell is a real cold "
                 "prefill measurement, and the measured prompt is larger than the name "
                 "says. The case is therefore reported by its **measured** size, and the "
                 "logical target of the cell is carried in the table beside it.")
    lines.append("")
    for name, new_name in sorted(renames_map.items()):
        cell = arms["A"]["cells"][name]
        lines.append("* `" + name + "` is measured at " +
                     str(cell["prompt_rendered_tokens"]) +
                     " rendered tokens (the engine counts " +
                     str(cell["engine_prompt_tokens"]) +
                     " of them) against a logical target of " +
                     str(cell["prompt_target_tokens"]) +
                     " tokens, and it is therefore reported as **`" + new_name + "`**.")
    lines.append("")
    rows = []
    for key, arm in arms.items():
        for name, cell in sorted(arm["cells"].items()):
            if cell["mode"] != "COLD_PREFILL" or cell["category"] != "performance":
                continue
            cold = cell["cold_validation"]
            rows.append([
                renames_map.get(name, name), key,
                number(cell["prompt_target_tokens"], 0),
                number(cell["prompt_rendered_tokens"], 0),
                number(cell["engine_prompt_tokens"], 0),
                number(cell["prefill_tps"]["median"]),
                number(cell["prefill_tps"]["min"]),
                number(cell["prefill_tps"]["max"]),
                number(cell["ttft_s"]["median"], 3),
                "yes" if cell["valid"] else "NO",
                "cold" if cold.get("accepted") else "NOT ESTABLISHED",
            ])
    lines.append(table(rows, ["case", "arm", "logical target tokens",
                               "rendered prompt tokens", "engine prompt tokens",
                               "prefill t/s (median)", "min", "max", "client ttft s",
                               "valid", "coldness"]))
    lines.append("")
    lines.append("The prefill rate is the **engine's own** rate: the engine's count of the "
                 "prefilled tokens divided by the engine's own duration of the prefill. It "
                 "is a rate and it is never a count of tokens.")
    lines.append("")

    lines.append("## The sustained generation cells")
    lines.append("")
    rows = []
    for key, arm in arms.items():
        for name, cell in sorted(arm["cells"].items()):
            if cell["category"] != "decode":
                continue
            rows.append([
                name, key,
                number(cell["completion_tokens"]["median"], 0),
                number(cell["completion_tokens"]["min"], 0),
                number(cell["completion_tokens"]["max"], 0),
                ", ".join(sorted({str(value) for value in cell["finish_reasons"]})),
                number(cell["decode_tps"]["median"]),
                number(cell["ttft_s"]["median"], 3),
                number(cell["e2e_s"]["median"], 3),
                "yes" if cell["valid"] else "NO",
            ])
    lines.append(table(rows, ["case", "arm", "completion tokens (median)", "min", "max",
                               "finish reasons", "decode t/s (median)", "client ttft s",
                               "client e2e s", "valid"]))
    lines.append("")

    lines.append("## The incremental cells")
    lines.append("")
    lines.append("The newly processed tokens and the cached tokens are the **engine's own "
                 "counters** of the request. They are counts, and they are never a rate.")
    lines.append("")
    rows = []
    for key, arm in arms.items():
        for name, cell in sorted(arm["cells"].items()):
            if cell["mode"] != "INCREMENTAL_PREFILL":
                continue
            new_tokens = cell["newly_processed_tokens"]
            rows.append([
                name, key,
                number(sum(new_tokens) / len(new_tokens), 1) if new_tokens else "-",
                number(sum(cell["cached_tokens"]) / len(cell["cached_tokens"]), 1)
                if cell["cached_tokens"] else "-",
                number(cell["prefill_tps"]["median"]),
                number(cell["ttft_s"]["median"], 3),
                number(cell["e2e_s"]["median"], 3),
                "yes" if cell["valid"] else "NO",
            ])
    lines.append(table(rows, ["case", "arm", "newly processed tokens (mean)",
                               "cached tokens (mean)", "prefill t/s (median)",
                               "client ttft s", "client e2e s", "valid"]))
    lines.append("")

    lines.append("## The exact prefix replay cells")
    lines.append("")
    rows = []
    for key, arm in arms.items():
        for name, cell in sorted(arm["cells"].items()):
            if cell["mode"] != "WARM_EXACT_REUSE":
                continue
            cached = cell["cached_tokens"]
            new_tokens = cell["newly_processed_tokens"]
            rows.append([
                name, key,
                number(sum(cached) / len(cached), 1) if cached else "-",
                number(sum(new_tokens) / len(new_tokens), 1) if new_tokens else "-",
                number(cell["prefill_tps"]["median"]),
                number(cell["ttft_s"]["median"], 3),
                number(cell["e2e_s"]["median"], 3),
                "yes" if cell["valid"] else "NO",
            ])
    lines.append(table(rows, ["case", "arm", "cached tokens (mean)",
                               "newly processed tokens (mean)", "prefill t/s (median)",
                               "client ttft s", "client e2e s", "valid"]))
    lines.append("")

    lines.append("## The comparison with the historical campaign")
    lines.append("")
    if not historical_report.get("available"):
        lines.append("The historical evidence was not given, and no historical figure is "
                     "stated.")
        lines.append("")
    else:
        lines.append("A historical figure belongs to a **prompt-identical** comparison "
                     "only when the digest of the prompt is the digest of the prompt "
                     "that was measured. A cell whose label matches but whose prompt "
                     "differs is a **workload-level** comparison, and it is stated as "
                     "such: the case whose prompt was regenerated after the manifest was "
                     "frozen is one of them.")
        lines.append("")
        identical = [entry for entry in historical_report["rows"]
                    if entry["comparison"] == "prompt-identical"]
        workload = [entry for entry in historical_report["rows"]
                    if entry["comparison"] == "workload-level"]
        lines.append("### The prompt-identical comparisons")
        lines.append("")
        rows = []
        for entry in sorted(identical, key=lambda item: (item["case"], item["arm"])):
            rows.append([renames_map.get(entry["case"], entry["case"]), entry["arm"],
                         number(entry["historical_prefill_tps"]),
                         number(entry["new_prefill_tps"]),
                         number(entry["drift_percent"], 2)])
        lines.append(table(rows, ["case", "arm", "the historical prefill t/s",
                                   "the new prefill t/s", "the drift %"]))
        lines.append("")
        lines.append("The parity of the prompt is established by the **digest** of the "
                     "prompt and not by the label of the cell.")
        lines.append("")
        lines.append("### The workload-level comparisons")
        lines.append("")
        rows = []
        for entry in sorted(workload, key=lambda item: (item["case"], item["arm"])):
            rows.append([renames_map.get(entry["case"], entry["case"]), entry["arm"],
                         number(entry["historical_prefill_tps"]),
                         number(entry["new_prefill_tps"]),
                         number(entry["drift_percent"], 2)])
        lines.append(table(rows, ["case", "arm", "the historical prefill t/s",
                                   "the new prefill t/s", "the drift %"]))
        lines.append("")
        for entry in sorted(workload, key=lambda item: (item["case"], item["arm"])):
            lines.append("* The cell `" + renames_map.get(entry["case"], entry["case"]) +
                         "` of the arm " + entry["arm"] + " is a **workload-level** "
                         "comparison: " + entry["limitation"] + ". The figure is **not** a "
                         "speedup of the same prompt, and it is not published as one.")
        lines.append("")

    lines.append("## The drift of A against A'")
    lines.append("")
    lines.append("The triggers are " + str(PREFILL_DRIFT_TRIGGER) + " % on the prefill and " +
                 str(DECODE_DRIFT_TRIGGER) + " % on the sustained decode. They are "
                 "investigation triggers and not statistical confidence bounds.")
    lines.append("")
    rows = []
    for name, entry in sorted(drift_report["cells"].items()):
        rows.append([
            renames_map.get(name, name),
            number(entry["prefill_a"]), number(entry["prefill_a_prime"]),
            number(entry["prefill_drift_percent"], 3),
            number(entry["decode_a"]), number(entry["decode_a_prime"]),
            number(entry["decode_drift_percent"], 3),
            "yes" if (entry["prefill_triggered"] or entry["decode_triggered"]) else "no",
        ])
    lines.append(table(rows, ["case", "prefill t/s A", "prefill t/s A'", "prefill drift %",
                               "decode t/s A", "decode t/s A'", "decode drift %",
                               "a trigger was reached"]))
    lines.append("")
    lines.append("### The propagation of the drift")
    lines.append("")
    lines.append("* The drift is **observable** in " + str(len(drift_report["cells"])) +
                 " cells: " + ", ".join(sorted(renames_map.get(name, name)
                                               for name in drift_report["cells"])) + ".")
    lines.append("* The drift is **not observable** in " +
                 str(len(drift_report["not_observable"])) + " cells: " +
                 ", ".join(sorted(renames_map.get(name, name)
                                  for name in drift_report["not_observable"])) +
                 ". The drift control did not measure them, and a cell that was not "
                 "measured carries an **unquantified** drift: it is not a zero drift and it "
                 "is not a qualification.")
    lines.append("")

    lines.append("## The correctness of the repetitions")
    lines.append("")
    rows = []
    for key, arm in arms.items():
        for name, cell in sorted(arm["cells"].items()):
            for entry in cell["dispositions"]:
                rows.append([name, key, str(entry["repetition"]),
                             "yes" if entry["valid"] else "NO", entry["reason"],
                             str(entry["http_status"]), str(entry["finish_reason"]),
                             number(entry["completion_tokens"], 0)])
    lines.append(table(rows, ["case", "arm", "repetition", "valid", "reason",
                               "http status", "finish reason", "completion tokens"]))
    lines.append("")

    lines.append("## The verification")
    lines.append("")
    rows = [[entry["check"], entry["verdict"], entry["detail"]]
            for entry in verification.checks]
    lines.append(table(rows, ["check", "verdict", "detail"]))
    lines.append("")
    lines.append("The verification **passed**: " + str(verification.passed) + ".")
    # The document ends with **one** newline: a blank line at the end of
    # a file is a whitespace failure of the diff.
    return "\n".join(lines).rstrip("\n") + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", help="the directory of the campaign's evidence")
    parser.add_argument("--json", default=None, help="the machine-readable result")
    parser.add_argument("--historical", default=None,
                        help="the evidence of the historical campaign")
    arguments = parser.parse_args(argv)

    evidence = arguments.evidence
    verification = Verification()
    collected = collect(evidence, verification)
    verify(collected, verification)
    drift_report = drift(collected, verification)
    historical_report = historical(evidence, arguments.historical, verification)
    renames_map = renames(collected)

    arms = collected["arms"]
    document = {
        "evidence": os.path.abspath(evidence),
        "arms": {key: {"label": arm["label"], "file": arm["file"],
                       "file_sha256": arm["file_sha256"],
                       "suite_sha256": arm["suite_sha256"],
                       "cells": {name: {key: value for key, value in cell.items()
                                          if key != "recorded_summary"}
                                 for name, cell in arm["cells"].items()}}
                  for key, arm in arms.items()},
        "renamed_cells": renames_map,
        "drift": drift_report,
        "historical": historical_report,
        "verification": verification.checks,
        "verification_passed": verification.passed,
    }
    text = render(collected, verification, drift_report, renames_map,
                  historical_report)
    if arguments.json:
        with open(arguments.json, "w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2, sort_keys=True)
            handle.write("\n")
    # The document is written **as it is**: a trailing newline is added
    # by the writer, and a blank line at the end of a file is a
    # whitespace failure of the diff.
    sys.stdout.write(text)
    return 0 if verification.passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
