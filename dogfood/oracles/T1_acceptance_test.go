package main

import (
	"strings"
	"testing"
)

// TestDogfoodT1ClaimListLimit is the task-specific acceptance oracle of
// the task T1.
//
// The task: the command that lists the claim records of a run bundle
// gains an option that limits the number of records that it prints.
//
// The oracle is **deterministic** and it observes the **output** of the
// command: three claims are created, the command is asked for two, and
// the number of printed records must be exactly two.
//
// The oracle is **frozen**: it lives outside the mutable worktree of the
// agent, it is copied into the checkout by the harness, and it is never
// part of the work that the agent may change.
func TestDogfoodT1ClaimListLimit(t *testing.T) {
	tmp := t.TempDir()
	runID := "run-test-20260101T000000Z-dogfood01"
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
		[]string{"--root", tmp, "--run-id", runID, "--limit", "2"}, runWitnessClaimList)
	if code != 0 {
		t.Fatalf("the list command failed with %d: %s", code, stderr)
	}
	records := 0
	for _, line := range strings.Split(strings.TrimSpace(stdout), "\n") {
		if strings.HasPrefix(line, "claim-") {
			records++
		}
	}
	if records != 2 {
		t.Fatalf("the limit was not applied: %d records were printed, want 2: %q", records, stdout)
	}
}
