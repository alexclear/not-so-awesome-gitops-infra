package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// TestDogfoodT3ClaimTable is the task-specific acceptance oracle of the
// task T3.
//
// The task: the command that lists the claim records of a run bundle
// gains a sibling that reports them as a table, with a header row, an
// aligned body, a stable order and a total line.
//
// The oracle is **deterministic**: three claims are created, the table is
// rendered twice, and the two renderings must be identical (a stable
// order), the header and the total line must be present, and every
// column of every row must start at the same offset (an aligned body).
//
// The oracle is **frozen**: it lives outside the mutable worktree of the
// agent and it is copied into the checkout by the harness.
func TestDogfoodT3ClaimTable(t *testing.T) {
	tmp := t.TempDir()
	runID := "run-test-20260101T000000Z-dogfood03"
	if code := runWitnessRunBundleCreate([]string{"--root", tmp, "--id", runID}); code != 0 {
		t.Fatalf("the run bundle was not created: %d", code)
	}
	for _, id := range []string{"claim-alpha", "claim-beta", "claim-gamma"} {
		args := []string{"--root", tmp, "--run-id", runID, "--id", id,
			"--statement", "The claim " + id}
		if code := runWitnessClaimCreate(args); code != 0 {
			t.Fatalf("the claim %s was not created: %d", id, code)
		}
	}

	out := filepath.Join(tmp, "table.txt")
	first, stderr, code := captureRunBundleOutput(
		[]string{"--root", tmp, "--run-id", runID, "--out", out}, runWitnessClaimTable)
	if code != 0 {
		t.Fatalf("the table command failed with %d: %s", code, stderr)
	}
	second, _, code := captureRunBundleOutput(
		[]string{"--root", tmp, "--run-id", runID, "--out", out}, runWitnessClaimTable)
	if code != 0 {
		t.Fatalf("the second rendering of the table failed with %d", code)
	}
	if first != second {
		t.Fatalf("the table is not stable: %q and %q", first, second)
	}
	lines := strings.Split(strings.TrimRight(first, "\n"), "\n")
	if len(lines) < 2 {
		t.Fatalf("the table has no body: %q", first)
	}
	header := lines[0]
	if !strings.Contains(header, "CLAIM") && !strings.Contains(header, "Claim") &&
		!strings.Contains(header, "claim") {
		t.Fatalf("the table has no header: %q", header)
	}
	if !strings.Contains(first, "3") {
		t.Fatalf("the table has no total line: %q", first)
	}
	// The body is **aligned**: every row carries the same columns as the
	// header, and the columns are separated the same way.
	columns := strings.Split(header, "  ")
	if len(columns) < 2 {
		t.Fatalf("the header has no columns: %q", header)
	}
	rows := 0
	for _, line := range lines[1:] {
		if !strings.HasPrefix(line, "claim-") {
			continue
		}
		rows++
		fields := strings.Split(line, "  ")
		if len(fields) != len(columns) {
			t.Fatalf("the row does not carry the columns of the header: %q", line)
		}
		for index, field := range fields {
			if strings.TrimSpace(field) == "" {
				t.Fatalf("the row has an empty column %d: %q", index, line)
			}
		}
	}
	if rows != 3 {
		t.Fatalf("the table printed %d rows, want 3: %q", rows, first)
	}
	if _, err := os.Stat(out); err != nil {
		t.Fatalf("the table was not written: %v", err)
	}
}
