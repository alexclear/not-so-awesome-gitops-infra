package main

import (
	"strings"
	"testing"
)

// TestDogfoodT2ClaimListSelection is the task-specific acceptance oracle
// of the task T2.
//
// The task: the command that lists the claim records of a run bundle
// gains an option that selects one record by its identity.
//
// The oracle creates three claims, asks for one of them, and requires
// that **exactly** that record is printed: the selection must not change
// the order of the records that it keeps.
//
// The oracle is **frozen**: it lives outside the mutable worktree of the
// agent and it is copied into the checkout by the harness.
func TestDogfoodT2ClaimListSelection(t *testing.T) {
	tmp := t.TempDir()
	runID := "run-test-20260101T000000Z-dogfood02"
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

	stdout, stderr, code := captureRunBundleOutput(
		[]string{"--root", tmp, "--run-id", runID, "--id", "claim-beta"}, runWitnessClaimList)
	if code != 0 {
		t.Fatalf("the list command failed with %d: %s", code, stderr)
	}
	records := 0
	for _, line := range strings.Split(strings.TrimSpace(stdout), "\n") {
		if strings.HasPrefix(line, "claim-") {
			records++
			if !strings.HasPrefix(line, "claim-beta") {
				t.Fatalf("the selection printed another record: %q", line)
			}
		}
	}
	if records != 1 {
		t.Fatalf("the selection was not applied: %d records were printed, want 1: %q", records, stdout)
	}
}
