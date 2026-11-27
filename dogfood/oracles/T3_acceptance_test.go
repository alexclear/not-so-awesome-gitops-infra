package main

import (
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

// TestDogfoodT3ClaimTable is the task-specific acceptance oracle of
// the task T3.
//
// The task: the command that lists the claim records of a run bundle
// gains a table view: a header row, an aligned body, a stable order and
// a total line. The table may also be written to a file.
//
// The oracle is **deterministic**: three claims are created, the table
// is rendered twice, and the two renderings must be identical (a stable
// order), the header and the total line must be present, every column of
// every row must be present (an aligned body), the records must appear
// in the order of the store, and the file that receives the table must
// carry exactly that table.
//
// The oracle exercises the **existing** command boundary
// (“runWitnessClaimList“): it never names a function that the frozen
// commit does not have, and a solution that does not add the options is
// a **failing assertion** and never a compilation error.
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
	_, stderr, code := captureRunBundleOutput(
		[]string{"--root", tmp, "--run-id", runID, "--table", "--out", out}, runWitnessClaimList)
	if code != 0 {
		t.Fatalf("the table command failed with %d: %s", code, stderr)
	}
	first, err := os.ReadFile(out)
	if err != nil {
		t.Fatalf("the table was not written: %v", err)
	}
	_, _, code = captureRunBundleOutput(
		[]string{"--root", tmp, "--run-id", runID, "--table", "--out", out}, runWitnessClaimList)
	if code != 0 {
		t.Fatalf("the second rendering of the table failed with %d", code)
	}
	second, err := os.ReadFile(out)
	if err != nil {
		t.Fatalf("the table was not written by the second rendering: %v", err)
	}
	if string(first) != string(second) {
		t.Fatalf("the table is not stable: %q and %q", string(first), string(second))
	}
	lines := strings.Split(strings.TrimRight(string(first), "\n"), "\n")
	if len(lines) < 2 {
		t.Fatalf("the table has no body: %q", string(first))
	}
	header := lines[0]
	if !strings.Contains(strings.ToLower(header), "claim") {
		t.Fatalf("the table has no header: %q", header)
	}
	// The **total line**: the last line of the table carries the number of
	// records that it reports.
	total := lines[len(lines)-1]
	if !strings.Contains(total, "3") {
		t.Fatalf("the table has no total line: %q", total)
	}
	// The body is **aligned**: every row carries the same columns as the
	// header, the columns are separated by the same gap, and every
	// column of every row starts at the offset of that column of the
	// header.
	gap := regexp.MustCompile(`\s{2,}`)
	columns := gap.Split(header, -1)
	if len(columns) < 2 {
		t.Fatalf("the header has no columns: %q", header)
	}
	// The start of every column: the first column starts at the
	// beginning of the line, and every other column starts where the
	// gap that precedes it ends.
	columnStarts := func(line string) []int {
		starts := []int{0}
		for _, offset := range gap.FindAllStringIndex(line, -1) {
			starts = append(starts, offset[1])
		}
		return starts
	}
	headerOffsets := columnStarts(header)
	rows := 0
	for _, line := range lines[1:] {
		if !strings.HasPrefix(line, "claim-") {
			continue
		}
		rows++
		fields := gap.Split(line, -1)
		if len(fields) != len(columns) {
			t.Fatalf("the row does not carry the columns of the header: %q", line)
		}
		for index, field := range fields {
			if strings.TrimSpace(field) == "" {
				t.Fatalf("the row has an empty column %d: %q", index, line)
			}
		}
		offsets := columnStarts(line)
		for index, offset := range offsets {
			if offset != headerOffsets[index] {
				t.Fatalf("the column %d of the row starts at %d and not at %d: %q",
					index, offset, headerOffsets[index], line)
			}
		}
	}
	if rows != 3 {
		t.Fatalf("the table printed %d rows, want 3: %q", rows, string(first))
	}
	// The **order** of the records is the order of the store: the rows
	// are the claims in the order of their identities.
	want := []string{"claim-alpha", "claim-beta", "claim-gamma"}
	index := 0
	for _, line := range lines[1:] {
		if !strings.HasPrefix(line, "claim-") {
			continue
		}
		if !strings.HasPrefix(line, want[index]) {
			t.Fatalf("the records are not in the expected order: %q, want %q",
				line, want[index])
		}
		index++
	}
}
