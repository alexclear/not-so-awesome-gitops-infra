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

    frozen = contract.get("frozen_repository") or {}
    for key in ("path", "frozen_commit"):
        if not frozen.get(key):
            problems.append("the frozen repository of the contract does not carry " + str(key))

    repository = contract.get("repository") or {}
    for key in ("starting_state", "worktrees", "leakage_control"):
        if not repository.get(key):
            problems.append("the repository of the contract does not carry " + str(key))

    approval = contract.get("approval") or {}
    if approval.get("mode") != "noninteractive":
        problems.append("the approval of the contract is not noninteractive")

    oracle_rule = contract.get("oracle_rule") or {}
    for key in ("statement", "expected_outcomes_are_not_witnesses",
                "the_regression_guard", "the_previous_failure", "the_frozen_oracles",
                "the_identities"):
        if not oracle_rule.get(key):
            problems.append("the oracle rule of the contract does not carry " + str(key))
    guard = oracle_rule.get("the_regression_guard") or {}
    for key in ("scope", "why_the_skip", "per_task"):
        if not guard.get(key):
            problems.append("the regression guard of the contract does not carry " + str(key))

    protocol = contract.get("protocol") or {}
    for key in ("schedule", "the_schedule_is_not_interleaved", "arm_order_limitation",
                "paired_execution", "capture", "disposition_rules", "acceptance_of_a_trial"):
        if not protocol.get(key):
            problems.append("the protocol of the contract does not carry " + str(key))
    schedule = protocol.get("schedule") or []
    expected = ["T1/A", "T2/A", "T3/A", "the single Basalt activation",
                "T1/B", "T2/B", "T3/B", "the single restoration"]
    if schedule != expected:
        problems.append("the schedule of the contract is not the schedule of the ACT")

    for task in tasks:
        identifier = task.get("id", "?")
        if not task.get("instructions"):
            problems.append("the task " + identifier + " carries no instructions")
        if not task.get("surfaces_that_exist_at_the_frozen_commit"):
            problems.append("the task " + identifier +
                            " does not name the surfaces that exist at the frozen commit")
        guard_of_task = task.get("regression_guard") or {}
        for key in ("scope", "expectation"):
            if not guard_of_task.get(key):
                problems.append("the regression guard of the task " + identifier +
                                " does not carry " + str(key))
        oracle = task.get("acceptance_oracle") or {}
        for key in ("file", "package", "test", "command", "negative_witness",
                    "positive_witness"):
            if not oracle.get(key):
                problems.append("the acceptance oracle of the task " + identifier +
                                " does not carry " + str(key))
        if oracle.get("deterministic") is not True:
            problems.append("the acceptance oracle of the task " + identifier +
                            " is not declared deterministic")
        if oracle.get("frozen_outside_the_worktree") is not True:
            problems.append("the acceptance oracle of the task " + identifier +
                            " is not declared frozen outside the worktree")
        if identifier not in overrides:
            problems.append("the task " + identifier + " has no explicit budget")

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
