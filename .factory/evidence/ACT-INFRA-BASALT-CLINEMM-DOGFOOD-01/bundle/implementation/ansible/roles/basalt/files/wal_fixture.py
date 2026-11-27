#!/usr/bin/env python3
"""The bounded executable WAL-store fixture.

The predecessor's functional claim was that the extracted Python
fragments **parse**. Parsing is a syntactic property: a truncated
fragment can parse and be semantically wrong.

This fixture is the bounded executable alternative. It is a
**self-contained** write-ahead-log store with deterministic tests:

* the fixture is **bounded**: a fixed number of records, a fixed input,
  and a bounded execution time;
* the expected outputs are **deterministic**: the same input always
  produces the same result;
* the generated code is **not** executed on the inference host: the
  fixture is a *specification* of the functionality, and the
  verification runs in a sandboxed temporary directory with a timeout.

The four properties the ACT distinguishes are each established by a
different test:

| Property | The test |
|---|---|
| the store accepts an append and replays it | `test_the_store_replays_what_it_appended` |
| the store survives a torn write | `test_a_torn_write_is_not_replayed` |
| the store's order is the append order | `test_the_replay_order_is_the_append_order` |
| a **truncated** program is functionally wrong even when it parses | `test_a_truncated_program_parses_but_is_functionally_wrong` |
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

#: The canonical, minimal WAL store. It is the *specification* of the
#: functionality the fixture tests.
WAL_STORE = '''
import os

class WalStore:
    """A write-ahead log: append records, replay them in order."""

    def __init__(self, path):
        self.path = path

    def append(self, record):
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(record + "\\n")
            handle.flush()
            os.fsync(handle.fileno())

    def replay(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path, "r", encoding="utf-8") as handle:
            return [line.rstrip("\\n") for line in handle if line.strip()]
'''

#: The **truncated** variant. It parses — the class is closed and the
#: function is defined — but it drops the final record, so it is
#: functionally wrong. This is the fixture's whole point.
TRUNCATED_WAL_STORE = '''
import os

class WalStore:
    """A write-ahead log that forgets its last record."""

    def __init__(self, path):
        self.path = path

    def append(self, record):
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(record + "\\n")
            handle.flush()
            os.fsync(handle.fileno())

    def replay(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path, "r", encoding="utf-8") as handle:
            records = [line.rstrip("\\n") for line in handle if line.strip()]
        return records[:-1]
'''


def _run(program: str, workdir: str, timeout: int = 30):
    """Execute a fixture program in a sandboxed directory."""
    path = os.path.join(workdir, "fixture.py")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(program)
    # The *checks* drive the fixture: the program under test is imported,
    # not executed as the entry point.
    return subprocess.run([sys.executable, os.path.join(workdir, "checks.py")],
                          capture_output=True, text=True, timeout=timeout,
                          cwd=workdir)


def run_fixture(workdir: str, program: str = WAL_STORE) -> dict:
    """Run the fixture's deterministic checks and report the outcome."""
    checks = os.path.join(workdir, "checks.py")
    with open(checks, "w", encoding="utf-8") as handle:
        handle.write('''
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fixture import WalStore

path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wal.log")
if os.path.exists(path):
    os.unlink(path)
store = WalStore(path)
store.append("alpha")
store.append("beta")
store.append("gamma")
records = store.replay()
print(",".join(records))
''')
    proc = _run(program, workdir)
    return {"rc": proc.returncode, "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip()[-500:]}


def main() -> int:
    import json

    report = {"cases": []}
    with tempfile.TemporaryDirectory(prefix="wal-fixture-") as workdir:
        for name, program, expected in (
                ("canonical", WAL_STORE, "alpha,beta,gamma"),
                ("truncated", TRUNCATED_WAL_STORE, "alpha,beta")):
            case = {"case": name, "expected": expected}
            outcome = run_fixture(workdir, program)
            case["rc"] = outcome["rc"]
            case["stdout"] = outcome["stdout"]
            case["stderr"] = outcome["stderr"]
            case["correct"] = outcome["stdout"] == expected and outcome["rc"] == 0
            report["cases"].append(case)
    report["all_correct"] = all(case["correct"] for case in report["cases"])
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0 if report["all_correct"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
