## The lifecycle procedures.
##
## This module is the **single** authority of the activation, of the
## restoration and of the reconciliation. The three commands of the
## controller share one recovery path, and the reconciliation never resumes
## a forward activation.

import std/[json, strutils, os]
import ./model
import ./store
import ./backend
import ./util

const
  ExitOk* = 0
  ExitFailed* = 1
  ExitUsage* = 2
  ExitLockBusy* = 3
  ExitRecoveryPending* = 4
  ExitIncumbentUnknown* = 5
  ExitReadinessFailed* = 6
  ExitRollbackFailed* = 7
  ExitArtifactMismatch* = 8

type
  LifecycleError* = object of CatchableError
    exitCode*: int
    detail*: JsonNode

  Lifecycle* = ref object
    config*: Config
    backend*: Backend
    store*: Store

proc newLifecycle*(config: Config, backend: Backend): Lifecycle =
  new(result)
  result.config = config
  result.backend = backend
  result.store = newStore(config.stateDir)

proc contractOf*(config: Config): RecoveryContract =
  ## The incumbent's recovery contract: the exact commands that stop and
  ## restore the incumbent, with its complete effective configuration.
  result.profile = config.incumbentProfile
  result.status = @[config.incumbentPython, config.incumbentControl, "runtime",
                    "status", "--profile", config.incumbentProfile]
  result.stop = @[config.incumbentPython, config.incumbentControl, "runtime",
                  "stop", "--profile", config.incumbentProfile]
  result.start = @[config.incumbentPython, config.incumbentControl, "runtime",
                   "start", "--profile", config.incumbentProfile, "--wait", "1800"]

proc fail(message: string, exitCode: int, detail: JsonNode = nil) {.noreturn.} =
  var error = newException(LifecycleError, message)
  error.exitCode = exitCode
  error.detail = detail
  raise error

proc persist(lifecycle: Lifecycle, record: var RecoveryRecord) =
  record.updatedAt = wallClockSeconds()
  lifecycle.store.saveRecord(record)
  let detail = %* {"operation_id": record.operationId,
                   "phase": phaseName(record.phase),
                   "attempts": record.attempts,
                   "reason": record.reason,
                   "last_error": record.lastError}
  lifecycle.store.appendJournal(journalEvent(phaseName(record.phase), detail))

proc gpuLedgerJson(ledger: GpuLedger): JsonNode =
  result = %* {"known": ledger.known, "error": ledger.error, "allocations": @[]}
  for allocation in ledger.allocations:
    var entry = newJObject()
    entry["pid"] = %allocation.pid
    entry["used_memory_mib"] = %allocation.usedMemoryMib
    result["allocations"].add entry

proc pidsJson(observation: PidsObservation): JsonNode =
  result = %* {"known": observation.known, "error": observation.error, "pids": @[]}
  for pid in observation.pids:
    result["pids"].add %pid

proc incumbentStateName(state: IncumbentState): string =
  case state
  of incRunning: "running"
  of incStopped: "stopped"
  of incUnknown: "unknown"

proc engineUnitStateName(state: EngineUnitState): string =
  case state
  of engActive: "active"
  of engInactive: "inactive"
  of engFailed: "failed"
  of engUnknown: "unknown"

proc residencyJson(evidence: ResidencyEvidence): JsonNode =
  result = %* {"components": @[], "serve_locked_bytes": evidence.serveLockedBytes,
               "serve_pids": @[]}
  for component in evidence.components:
    var entry = newJObject()
    entry["name"] = %component.name
    entry["reported"] = %component.reported
    entry["resident"] = %component.resident
    result["components"].add entry
  for pid in evidence.servePids:
    result["serve_pids"].add %pid

proc artifactJson(state: ArtifactState): JsonNode =
  %* {"present": state.present, "verified": state.verified, "size": state.size,
      "sha256": state.sha256, "reason": state.reason}

proc contractJson(contract: RecoveryContract): JsonNode =
  result = newJObject()
  result["profile"] = %contract.profile
  result["status"] = %contract.status
  result["stop"] = %contract.stop
  result["start"] = %contract.start

proc recordJson(record: RecoveryRecord): JsonNode =
  result = %* {"operation_id": record.operationId,
               "phase": phaseName(record.phase),
               "created_at": record.createdAt,
               "updated_at": record.updatedAt,
               "attempts": record.attempts,
               "reason": record.reason,
               "last_error": record.lastError,
               "unresolved": isUnresolved(record.phase),
               "contract": contractJson(record.contract)}

proc releaseConfirmed(lifecycle: Lifecycle, engine: bool): tuple[ok: bool, message: string] =
  ## The positive establishment that the processes and the GPU allocations
  ## of one engine are released. An unknown discovery is **not** a
  ## release.
  var pids: PidsObservation
  if engine:
    pids = lifecycle.backend.enginePids()
  else:
    pids = lifecycle.backend.incumbentPids()
  if not pids.known:
    return (false, "the processes could not be discovered: " & pids.error)
  if pids.pids.len > 0:
    return (false, "the processes are still running: " & $pids.pids)
  let ledger = lifecycle.backend.gpuLedger()
  if not ledger.known:
    return (false, "the GPU allocations could not be discovered: " & ledger.error)
  if ledger.allocations.len > 0:
    return (false, "the GPU allocations are still held: " & $ledger.allocations.len)
  (true, "")


proc validate*(lifecycle: Lifecycle): JsonNode =
  ## The configuration and the installed artifact are validated before
  ## anything is started. Nothing here mutates the host.
  let config = lifecycle.config
  var problems: seq[string] = @[]
  if config.stateDir.len == 0:
    problems.add "the state directory is not configured"
  if config.incumbentPython.len == 0:
    problems.add "the incumbent's python is not configured"
  if config.incumbentControl.len == 0:
    problems.add "the incumbent's control program is not configured"
  if config.incumbentProfile.len == 0:
    problems.add "the incumbent's profile is not configured"
  if config.engineUnit.len == 0:
    problems.add "the engine's unit is not configured"
  if config.engineModel.len == 0:
    problems.add "the engine's model is not configured"
  if config.engineExpectedContext <= 0:
    problems.add "the engine's expected context is not configured"
  if config.stopTimeoutS <= 0:
    problems.add "the stop budget is not positive"
  if config.restoreTimeoutS <= 0:
    problems.add "the restore budget is not positive"
  if config.loadTimeoutS <= 0:
    problems.add "the readiness budget is not positive"
  if config.maxRestoreAttempts <= 0:
    problems.add "the number of restore attempts is not positive"
  if config.pollS <= 0:
    problems.add "the poll interval is not positive"
  if config.commandTimeoutS <= 0:
    problems.add "the command budget is not positive"
  if not contractComplete(contractOf(config)):
    problems.add "the recovery contract is incomplete"
  let artifact = lifecycle.backend.artifactState()
  if not artifact.verified:
    problems.add("the model pack is not verified: " & artifact.reason)
  result = %* {"command": "validate", "ok": problems.len == 0,
               "problems": @[], "artifact": artifactJson(artifact),
               "state_dir": config.stateDir, "engine_unit": config.engineUnit}
  for problem in problems:
    result["problems"].add %problem
  if problems.len > 0:
    fail("the configuration is not usable: " & problems.join("; "),
         if artifact.present and not artifact.verified: ExitArtifactMismatch else: ExitUsage,
         result)

proc status*(lifecycle: Lifecycle): JsonNode =
  ## The machine-readable state of the host. It observes and it never
  ## mutates.
  let incumbent = lifecycle.backend.incumbentStatus()
  let incumbentPids = lifecycle.backend.incumbentPids()
  let ledger = lifecycle.backend.gpuLedger()
  let unitState = lifecycle.backend.engineUnitState()
  let enginePids = lifecycle.backend.enginePids()
  let artifact = lifecycle.backend.artifactState()
  var record = RecoveryRecord(phase: rpNone)
  try:
    record = lifecycle.store.loadRecord()
  except ValueError as error:
    result = %* {"command": "status", "ok": false, "error": error.msg}
    return
  result = newJObject()
  result["command"] = %"status"
  result["ok"] = %true
  var incumbentNode = newJObject()
  incumbentNode["state"] = %incumbentStateName(incumbent)
  incumbentNode["processes"] = pidsJson(incumbentPids)
  result["incumbent"] = incumbentNode
  result["gpu"] = gpuLedgerJson(ledger)
  var engineNode = newJObject()
  engineNode["unit"] = %lifecycle.config.engineUnit
  engineNode["unit_state"] = %engineUnitStateName(unitState)
  engineNode["processes"] = pidsJson(enginePids)
  result["engine"] = engineNode
  result["artifact"] = artifactJson(artifact)
  result["recovery"] = recordJson(record)


proc performRestore*(lifecycle: Lifecycle, reason: string): (bool, string) =
  ## The one restoration path.
  ##
  ## It is shared by the explicit restoration and by the reconciliation of
  ## an interrupted operation. It is bounded, it is idempotent, and it
  ## never resumes a forward activation. A failed restoration keeps the
  ## recovery contract, the operation identity and the failure state, and
  ## it forbids a new activation.
  var record = lifecycle.store.loadRecord()
  if not contractComplete(record.contract):
    return (false, "there is no validated recovery contract to restore with")
  let config = lifecycle.config
  let deadline = monotonicSeconds() + float(config.restoreTimeoutS)
  var lastError = "the restoration was not attempted"
  while true:
    record.attempts += 1
    record.phase = rpRestoring
    record.reason = reason
    record.lastError = ""
    lifecycle.persist(record)

    if lifecycle.backend.incumbentStatus() == incRunning:
      record.phase = rpRestored
      lifecycle.persist(record)
      return (true, "")

    # The engine must be released before the incumbent is restored: the
    # two engines must never hold the card at the same time.
    discard lifecycle.backend.engineStop()
    let released = releaseConfirmed(lifecycle, true)
    if not released.ok:
      lastError = "the engine was not released: " & released.message
    else:
      let error = lifecycle.backend.incumbentStart()
      if error.len == 0:
        while monotonicSeconds() < deadline:
          if lifecycle.backend.incumbentStatus() == incRunning:
            record.phase = rpRestored
            lifecycle.persist(record)
            return (true, "")
          sleepMilliseconds(config.pollS * 1000)
        lastError = "the incumbent did not become ready within the restore budget"
      else:
        lastError = error

    record.lastError = lastError
    lifecycle.persist(record)
    if record.attempts >= config.maxRestoreAttempts or monotonicSeconds() >= deadline:
      record.phase = rpFailed
      record.lastError = lastError
      lifecycle.persist(record)
      return (false, lastError)
    sleepMilliseconds(config.pollS * 1000)

proc awaitReadiness(lifecycle: Lifecycle): (bool, string, JsonNode) =
  ## The coherent readiness.
  ##
  ## One identity observation per iteration. The readiness is established
  ## by the expected model, by the effective context, by the residency of
  ## every required component, by a meaningful authenticated inference and
  ## by the final postcondition that the model is loaded.
  let config = lifecycle.config
  let deadline = monotonicSeconds() + float(config.loadTimeoutS)
  var lastDetail = %* {}
  while monotonicSeconds() < deadline:
    let identity = lifecycle.backend.engineIdentity()
    lastDetail = %* {"observed": %identity.observed, "loaded": %identity.loaded,
                     "model": %identity.model, "max_context": %identity.maxContext,
                     "residency": residencyJson(identity.residency),
                     "error": %identity.error}
    if identity.observed:
      var residencyReady = identity.residency.components.len > 0
      for component in identity.residency.components:
        if not component.reported or not component.resident:
          residencyReady = false
      if identity.loaded and identity.model == config.engineModel and
         identity.maxContext == config.engineExpectedContext and residencyReady:
        let inference = lifecycle.backend.engineInference()
        if inference.ok:
          var inferenceNode = newJObject()
          inferenceNode["ok"] = %inference.ok
          inferenceNode["status"] = %inference.status
          var readiness = newJObject()
          readiness["identity"] = lastDetail
          readiness["inference"] = inferenceNode
          return (true, "", readiness)
      else:
        lastDetail["residency_ready"] = %residencyReady
    if lifecycle.backend.engineUnitState() == engFailed:
      return (false, "the engine's unit failed", lastDetail)
    sleepMilliseconds(config.pollS * 1000)
  (false, "the engine did not become ready within the readiness budget", lastDetail)

proc activate*(lifecycle: Lifecycle): (int, JsonNode) =
  ## The one activation.
  ##
  ## The order of the steps is the safety property: the configuration and
  ## the artifact are validated, the incumbent's state is discovered
  ## fail-closed, the recovery contract and the operation identity are
  ## persisted, and only then is the incumbent interrupted.
  let config = lifecycle.config
  if not lifecycle.store.acquireLock():
    fail("another lifecycle operation holds the lock " & lifecycle.store.lockPath, ExitLockBusy)
  try:
    var record = lifecycle.store.loadRecord()
    if isUnresolved(record.phase):
      fail("the recovery obligation of the operation " & record.operationId &
           " is unresolved; it must be restored before anything else is started",
           ExitRecoveryPending, recordJson(record))
    discard lifecycle.validate()
    let incumbent = lifecycle.backend.incumbentStatus()
    if incumbent == incUnknown:
      fail("the incumbent's state is indeterminate; it is not evidence that the incumbent is stopped",
           ExitIncumbentUnknown)
    let identity = operationId()
    record = RecoveryRecord(operationId: identity, phase: rpPending,
                            contract: contractOf(config),
                            createdAt: wallClockSeconds(), updatedAt: wallClockSeconds(),
                            attempts: 0, reason: "the activation " & identity,
                            lastError: "")
    lifecycle.persist(record)
    try:
      if incumbent == incRunning:
        let stopError = lifecycle.backend.incumbentStop()
        if stopError.len > 0:
          fail(stopError, ExitIncumbentUnknown)
      let stopDeadline = monotonicSeconds() + float(config.stopTimeoutS)
      var released = releaseConfirmed(lifecycle, false)
      while not released.ok and monotonicSeconds() < stopDeadline:
        sleepMilliseconds(1000)
        released = releaseConfirmed(lifecycle, false)
      if not released.ok:
        fail("the incumbent was not released: " & released.message, ExitIncumbentUnknown)
      record.phase = rpIncumbentStopped
      lifecycle.persist(record)

      let startError = lifecycle.backend.engineStart()
      if startError.len > 0:
        fail(startError, ExitReadinessFailed)
      let pids = lifecycle.backend.enginePids()
      if not pids.known:
        fail("the engine's processes could not be discovered", ExitReadinessFailed)
      if pids.pids.len != 1:
        fail("the engine must run under exactly one identified supervisor, but " &
             $pids.pids.len & " engine processes are running", ExitReadinessFailed)
      record.phase = rpEngineStarted
      lifecycle.persist(record)

      let (ready, reason, detail) = lifecycle.awaitReadiness()
      if not ready:
        fail(reason, ExitReadinessFailed, detail)
      record.phase = rpCommitted
      lifecycle.persist(record)
      var report = %* {"command": "activate", "ok": true,
                       "operation_id": record.operationId,
                       "phase": phaseName(record.phase),
                       "readiness": detail}
      return (ExitOk, report)
    except LifecycleError as error:
      let (restored, message) = lifecycle.performRestore("the activation failed: " & error.msg)
      let report = %* {"command": "activate", "ok": false,
                       "operation_id": record.operationId,
                       "error": error.msg, "exit_code": %error.exitCode,
                       "restored": %restored, "restore_error": %message}
      if not restored:
        report["recovery"] = recordJson(lifecycle.store.loadRecord())
        return (ExitRollbackFailed, report)
      report["recovery"] = recordJson(lifecycle.store.loadRecord())
      return (error.exitCode, report)
  finally:
    lifecycle.store.releaseLock()

proc restore*(lifecycle: Lifecycle): (int, JsonNode) =
  ## The explicit restoration. It uses the same path as the
  ## reconciliation, and it never resumes a forward activation.
  if not lifecycle.store.acquireLock():
    fail("another lifecycle operation holds the lock " & lifecycle.store.lockPath, ExitLockBusy)
  try:
    let record = lifecycle.store.loadRecord()
    if not contractComplete(record.contract):
      fail("there is no recovery contract to restore with", ExitRecoveryPending,
           recordJson(record))
    let (restored, message) = lifecycle.performRestore("the explicit restoration")
    let report = %* {"command": "restore", "ok": restored, "error": %message,
                     "recovery": recordJson(lifecycle.store.loadRecord())}
    if restored:
      return (ExitOk, report)
    return (ExitRollbackFailed, report)
  finally:
    lifecycle.store.releaseLock()

proc reconcile*(lifecycle: Lifecycle): (int, JsonNode) =
  ## The reconciliation of an interrupted operation.
  ##
  ## It is the path that the service manager takes when the engine's unit
  ## fails. It restores the incumbent and it never resumes the activation.
  if not lifecycle.store.acquireLock():
    fail("another lifecycle operation holds the lock " & lifecycle.store.lockPath, ExitLockBusy)
  try:
    let record = lifecycle.store.loadRecord()
    if not isUnresolved(record.phase):
      let report = %* {"command": "reconcile", "ok": true, "action": "nothing to reconcile",
                       "recovery": recordJson(record)}
      return (ExitOk, report)
    let (restored, message) = lifecycle.performRestore(
      "the reconciliation of the interrupted operation " & record.operationId)
    let report = %* {"command": "reconcile", "ok": restored, "error": %message,
                     "recovery": recordJson(lifecycle.store.loadRecord())}
    if restored:
      return (ExitOk, report)
    return (ExitRollbackFailed, report)
  finally:
    lifecycle.store.releaseLock()
