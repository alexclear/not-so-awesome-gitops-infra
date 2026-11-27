#!/usr/bin/env python3
"""The validation of the dogfood contract.

The contract of the next controlled dogfood is a **document that is
checked**, and this program is that check. It does not run an agent, it
does not touch an engine and it does not implement an execution
framework: it reads the contract and it refuses a contract that cannot
decide between the two engines.

The rules that the contract must satisfy:

  * every task is bounded, and its budget is explicit;
  * every task carries a **task-specific negative witness**: an oracle
    that passes on a wrong solution is not an oracle;
  * every task carries a **known-correct positive witness**: an oracle
    that fails on the right solution is not an oracle;
  * the two witnesses of a task expect **opposite** outcomes;
  * the acceptance oracle of a task is admissible only when it is green
    at the frozen commit, and the rule is stated per task: the failure of
    one task's oracle never invalidates the oracle of another task;
  * the starting state is clean and frozen, the worktrees are
    independent and disposable, the approval is noninteractive, and the
    two arms never share their state.

Usage:

    python3 scripts/basalt_dogfood_contract_check.py CONTRACT.json
"""

from __future__ import annotations

import json
import sys
from typing import Any


def check(contract: dict[str, Any]) -> list[str]:
    problems: list[str] = []

    tasks = contract.get("tasks") or []
    if len(tasks) != 3:
        problems.append("the contract must carry three bounded tasks, and it carries " +
                        str(len(tasks)))

    budgets = ((contract.get("budgets") or {}).get("per_task") or {})
    for key in ("wall_clock_s", "requests", "input_tokens", "output_tokens"):
        if not isinstance(budgets.get(key), int) or budgets.get(key, 0) <= 0:
            problems.append("the per-task budget does not carry a positive " + str(key))
    overrides = (contract.get("budgets") or {}).get("per_repetition_overrides") or {}

    repository = contract.get("repository") or {}
    for key in ("path", "frozen_commit", "starting_state", "worktrees", "leakage_control"):
        if not repository.get(key):
            problems.append("the repository of the contract does not carry " + str(key))

    approval = contract.get("approval") or {}
    if approval.get("mode") != "noninteractive":
        problems.append("the approval of the contract is not noninteractive")

    oracle_rule = contract.get("oracle_rule") or {}
    for key in ("statement", "preflight", "the_previous_failure", "scoping"):
        if not oracle_rule.get(key):
            problems.append("the oracle rule of the contract does not carry " + str(key))

    protocol = contract.get("protocol") or {}
    for key in ("paired_execution", "sequence", "capture", "disposition_rules"):
        if not protocol.get(key):
            problems.append("the protocol of the contract does not carry " + str(key))

    for task in tasks:
        identifier = task.get("id", "?")
        acceptance = task.get("acceptance") or {}
        if not acceptance.get("command"):
            problems.append("the task " + identifier + " carries no acceptance command")
        if not acceptance.get("timeout_s"):
            problems.append("the task " + identifier + " carries no acceptance timeout")
        negative = task.get("negative_witness") or {}
        positive = task.get("positive_witness") or {}
        for name, witness in (("negative", negative), ("positive", positive)):
            if not witness.get("description"):
                problems.append("the task " + identifier + " carries no " + name + " witness")
            if not witness.get("construction"):
                problems.append("the " + name + " witness of the task " + identifier +
                                " has no construction")
            if not witness.get("expected"):
                problems.append("the " + name + " witness of the task " + identifier +
                                " has no expected outcome")
        if negative.get("expected", "").upper().startswith("THE ORACLE PASSES") or \
                positive.get("expected", "").upper().startswith("THE ORACLE FAILS"):
            problems.append("the witnesses of the task " + identifier +
                            " do not expect opposite outcomes")
        if identifier not in overrides:
            problems.append("the task " + identifier + " has no explicit budget")
        if not task.get("instructions"):
            problems.append("the task " + identifier + " carries no instructions")

    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: basalt_dogfood_contract_check.py CONTRACT.json", file=sys.stderr)
        return 2
    with open(argv[0], "r", encoding="utf-8") as handle:
        contract = json.load(handle)
    problems = check(contract)
    for problem in problems:
        print("the contract is not admissible: " + problem, file=sys.stderr)
    if problems:
        return 1
    print("the contract is admissible: " + str(len(contract.get("tasks") or [])) +
          " bounded tasks, each with a negative and a positive witness")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
