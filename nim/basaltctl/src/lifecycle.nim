## The lifecycle procedures.
##
## This module is the **single** authority of the activation, of the
## restoration and of the reconciliation. The three commands of the
## controller share one recovery path, and the reconciliation never resumes
## a forward activation.

import std/[json, strutils]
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
  ExitPersistenceFailed* = 9
  ExitControllerMismatch* = 10  ## the installed controller is not the qualified artifact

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

proc contractOf*(config: Config, unitConfigDigest: string = ""): RecoveryContract =
  ## The incumbent's recovery contract: the exact commands that stop and
  ## restore the incumbent, with its complete effective configuration.
  ##
  ## The **effective configuration** of the persistent service is part of
  ## the contract when it is known: the restoration may only execute the
  ## unit whose effective configuration still carries that digest.
  result.profile = config.incumbentProfile
  result.status = @[config.incumbentPython, config.incumbentControl, "runtime",
                    "status", "--profile", config.incumbentProfile]
  result.stop = @[config.incumbentPython, config.incumbentControl, "runtime",
                  "stop", "--profile", config.incumbentProfile]
  result.start = @[config.incumbentPython, config.incumbentControl, "runtime",
                   "start", "--profile", config.incumbentProfile, "--wait", "1800"]
  result.processMatch = config.incumbentProcessMatch
  # The **persistent service** of the incumbent is part of the contract:
  # the restoration starts that unit, and the unit is what owns the
  # incumbent's processes.
  result.unit = config.incumbentUnit
  result.unitConfigDigest = unitConfigDigest
  result.identity = contractIdentity(result)

proc deploymentGate*(lifecycle: Lifecycle): (bool, string, JsonNode) =
  ## The **deployment gate**: the installed controller must be the
  ## qualified artifact before it may authorise the mutation of the
  ## incumbent.
  ##
  ## The gate is **hard**: the identity of the installed controller is
  ## the digest of the executable that is running, and it must be the
  ## identity of the qualified artifact. A controller whose identity
  ## differs is refused, and a controller whose identity cannot be
  ## established is refused as well: an unknown identity never
  ## authorises anything.
  ##
  ## The gate is evaluated **before** the lock is taken and before the
  ## incumbent is touched, and it is evaluated by the **same** authority
  ## for the activation, for the restoration and for the reconciliation.
  let config = lifecycle.config
  var detail = %* {"expected_sha256": config.controllerSha256,
                    "installed_sha256": "", "path": config.controllerPath}
  if config.controllerSha256.len == 0:
    detail["reason"] = %"the identity of the qualified controller is not configured"
    return (false, "the identity of the qualified controller is not configured", detail)
  let (known, digest, reason) = lifecycle.backend.controllerIdentity()
  if not known:
    detail["reason"] = %reason
    return (false, "the identity of the installed controller could not be established: " & reason,
            detail)
  detail["installed_sha256"] = %digest
  if digest != config.controllerSha256:
    detail["reason"] = %"the installed controller is not the qualified artifact"
    return (false, "the installed controller has the identity " & digest &
            " and the qualified artifact has the identity " & config.controllerSha256,
            detail)
  (true, "", detail)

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
    entry["evidence"] = %component.evidence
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
  result["identity"] = %contract.identity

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


proc effectiveUnitConfigDigest(lifecycle: Lifecycle): string =
  ## The digest of the **effective execution configuration** of the
  ## persistent service of the incumbent, or an empty string when it
  ## could not be established.
  let effective = lifecycle.backend.incumbentUnitConfig(lifecycle.config.incumbentUnit)
  if not effective.known:
    return ""
  effective.digest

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
  if config.incumbentUnit.len == 0:
    problems.add "the persistent service of the incumbent is not configured"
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
  if config.lockWaitS <= 0:
    problems.add "the wait for the lifecycle lock is not positive"
  if not contractComplete(contractOf(config, effectiveUnitConfigDigest(lifecycle))):
    problems.add "the recovery contract is incomplete"
  let artifact = lifecycle.backend.artifactState()
  if not artifact.verified:
    problems.add("the model pack is not verified: " & artifact.reason)
  # The **deployment gate** is reported by the validation as well: the
  # operator must be able to see that the installed controller is not the
  # qualified artifact before anything is started.
  let (gated, why, gateDetail) = deploymentGate(lifecycle)
  if not gated:
    problems.add("the deployment gate: " & why)
  result = %* {"command": "validate", "ok": problems.len == 0,
               "problems": @[], "artifact": artifactJson(artifact),
               "deployment_gate": gateDetail,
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


proc incumbentEstablished(lifecycle: Lifecycle,
                           contract: RecoveryContract): tuple[ok: bool, message: string] =
  ## The incumbent is established when its own control program says that
  ## it is running, when its own processes are observed, and when every
  ## GPU allocation that exists belongs to it.
  ##
  ## The status and the process discovery come from the **persisted**
  ## recovery contract: the identity of the incumbent that is restored is
  ## the identity of the contract, not the identity of the configuration
  ## that happens to be loaded now.
  ##
  ## A healthy incumbent may legitimately own GPU allocations. They are
  ## not a defect: they are attributed to the incumbent, and they are
  ## only a defect when they belong to somebody else.
  let state = lifecycle.backend.incumbentStatusCommand(contract.status)
  if state != incRunning:
    return (false, "the incumbent does not report that it is running")
  let pids = lifecycle.backend.incumbentPidsCommand(contract.processMatch)
  if not pids.known:
    return (false, "the incumbent's processes could not be discovered: " & pids.error)
  if pids.pids.len == 0:
    return (false, "the incumbent's processes are not observed")
  let ledger = lifecycle.backend.gpuLedger()
  if not ledger.known:
    return (false, "the GPU allocations could not be discovered: " & ledger.error)
  for allocation in ledger.allocations:
    if allocation.pid notin pids.pids:
      return (false, "the GPU allocation of the process " & $allocation.pid &
                   " does not belong to the incumbent")
  # The **ownership** of the incumbent is part of its establishment. The
  # incumbent must run under **its own** persistent service: a process
  # that belongs to the control group of the controller's unit is killed
  # when that unit ends, and the restoration would then publish a state
  # that does not survive.
  let unitState = lifecycle.backend.incumbentUnitState(contract.unit)
  if unitState != engActive:
    return (false, "the persistent service of the incumbent is not active")
  let ownership = lifecycle.backend.incumbentUnitOwns(contract.unit, pids.pids)
  if ownership.ownership != ovOwned:
    return (false, "the incumbent is not owned by its own persistent service: " &
            ownership.detail)
  (true, "")

type
  RestoreDecision* = enum
    rdAlreadyRestored   ## the incumbent is back and owns what it owns
    rdStartRequired     ## the incumbent is stopped and the card is free
    rdForbidden         ## every other observation forbids a start

proc enginePositivelyAbsent(lifecycle: Lifecycle): tuple[ok: bool, message: string] =
  ## The engine is **positively** absent: its unit is in a state that is
  ## known and that is not active, and it has no process. An unknown
  ## state is not an absence, and neither is an active unit.
  let unit = lifecycle.backend.engineUnitState()
  if unit == engUnknown:
    return (false, "the state of the engine's unit is not established")
  if unit == engActive:
    return (false, "the engine's unit is active")
  let pids = lifecycle.backend.enginePids()
  if not pids.known:
    return (false, "the engine's processes could not be discovered: " & pids.error)
  if pids.pids.len > 0:
    return (false, "the engine's processes are still running")
  (true, "")

proc restorationDecision(lifecycle: Lifecycle,
                         contract: RecoveryContract): (RestoreDecision, string) =
  ## The decision of the restoration: two authorized branches and
  ## everything else.
  ##
  ## **Already restored**: the engine is positively absent, the
  ## incumbent's persisted identity is established, and every GPU
  ## allocation that exists belongs to the incumbent.
  ##
  ## **Start required**: the engine is positively absent, the incumbent
  ## is positively stopped, the incumbent's processes are absent, and the
  ## GPU allocation ledger is positively empty.
  ##
  ## Every other observation **forbids** the start of the incumbent.
  let absent = enginePositivelyAbsent(lifecycle)
  if not absent.ok:
    return (rdForbidden, "the engine is not absent: " & absent.message)
  let status = lifecycle.backend.incumbentStatusCommand(contract.status)
  let pids = lifecycle.backend.incumbentPidsCommand(contract.processMatch)
  if not pids.known:
    return (rdForbidden,
            "the incumbent's processes could not be discovered: " & pids.error)
  let ledger = lifecycle.backend.gpuLedger()
  if not ledger.known:
    return (rdForbidden,
            "the GPU allocations could not be discovered: " & ledger.error)
  if status == incRunning:
    if pids.pids.len == 0:
      return (rdForbidden,
              "the incumbent reports that it is running, but its processes are not observed")
    for allocation in ledger.allocations:
      if allocation.pid notin pids.pids:
        return (rdForbidden,
                "the GPU allocation of the process " & $allocation.pid &
                " does not belong to the incumbent")
    # The incumbent that runs but is **not owned by its own persistent
    # service** is not a restoration: it belongs to the control group
    # of the controller, and the service manager kills it with that
    # group.
    let unitState = lifecycle.backend.incumbentUnitState(contract.unit)
    if unitState != engActive:
      return (rdForbidden, "the persistent service of the incumbent is not active")
    let ownership = lifecycle.backend.incumbentUnitOwns(contract.unit, pids.pids)
    if ownership.ownership != ovOwned:
      return (rdForbidden,
              "the incumbent is not owned by its own persistent service: " & ownership.detail)
    return (rdAlreadyRestored, "")
  if status == incStopped:
    if pids.pids.len > 0:
      return (rdForbidden,
              "the incumbent reports that it is stopped, but its processes are still running")
    if ledger.allocations.len > 0:
      return (rdForbidden, "the GPU allocations are not empty")
    return (rdStartRequired, "")
  (rdForbidden, "the state of the incumbent is not established")

proc performRestore*(lifecycle: Lifecycle, reason: string): (bool, string) =
  ## The one restoration path.
  ##
  ## It is shared by the explicit restoration and by the reconciliation of
  ## an interrupted operation. It is bounded, it is idempotent, and it
  ## never resumes a forward activation. A failed restoration keeps the
  ## recovery contract, the operation identity and the failure state, and
  ## it forbids a new activation.
  ##
  ## The restoration executes the **persisted** recovery contract. The
  ## command vectors of the record are the ones that were validated when
  ## the operation began, so a configuration that changed in the meantime
  ## cannot change the target of the restoration.
  var record: RecoveryRecord
  try:
    record = lifecycle.store.loadRecord()
  except ValueError as error:
    return (false, "the recovery record cannot be used: " & error.msg)
  if not contractComplete(record.contract):
    return (false, "there is no validated recovery contract to restore with")
  let config = lifecycle.config
  let deadline = monotonicSeconds() + float(config.restoreTimeoutS)
  var lastError = "the restoration was not attempted"
  while true:
    # The budget is checked **before** the attempt: a bounded restoration
    # must not spend one attempt more than it is allowed to.
    if record.attempts >= config.maxRestoreAttempts:
      record.phase = rpFailed
      record.lastError = lastError
      lifecycle.persist(record)
      return (false, lastError)
    if monotonicSeconds() >= deadline:
      record.phase = rpFailed
      record.lastError = lastError
      lifecycle.persist(record)
      return (false, lastError)

    record.attempts += 1
    record.phase = rpRestoring
    record.reason = reason
    record.lastError = ""
    lifecycle.persist(record)

    # The engine is stopped first: the two engines must never hold the
    # card at the same time. The decision below is the only authority
    # for the start of the incumbent.
    let stopError = lifecycle.backend.engineStop()
    let (decision, why) = restorationDecision(lifecycle, record.contract)
    if stopError.len > 0:
      lastError = "the engine was not stopped: " & stopError
    elif decision == rdForbidden:
      lastError = "the restoration is not authorised: " & why
    elif decision == rdAlreadyRestored:
      record.phase = rpRestored
      lifecycle.persist(record)
      return (true, "")
    else:
      # The incumbent is restored by **starting its own persistent
      # service**. The predecessor started a program of the incumbent's
      # control program: the program was a child of the controller, it
      # belonged to the control group of the controller's unit, and the
      # service manager killed it with that group when the unit ended.
      # The restored incumbent did not survive its own restoration.
      #
      # The unit is the incumbent's **own** ownership, and the
      # postcondition of the restoration includes the ownership: the
      # record reaches RESTORED only when the incumbent is running, when
      # its processes belong to its own unit, and when the record itself
      # is durable.
      #
      # The **execution authority** is established **before** the
      # command is executed: the effective configuration of the unit must
      # still carry the digest that the verified contract persisted. A
      # unit whose effective configuration drifted is not executed, and
      # the obligation stays unresolved: the digest of the record alone
      # does not authorise the execution of a target.
      if record.contract.unitConfigDigest.len == 0:
        lastError = "the recovery contract carries no effective configuration of the " &
                    "persistent service, and the execution of the unit is not authorised"
      else:
        let effective = lifecycle.backend.incumbentUnitConfig(record.contract.unit)
        if not effective.known:
          lastError = "the effective configuration of the persistent service could not be " &
                      "established: " & effective.digest
        elif effective.digest != record.contract.unitConfigDigest:
          lastError = "the effective configuration of the persistent service " &
                      record.contract.unit & " drifted, and the unit is not executed"
        else:
          let error = lifecycle.backend.incumbentUnitStart(record.contract.unit)
          if error.len == 0:
            while monotonicSeconds() < deadline:
              let ready = incumbentEstablished(lifecycle, record.contract)
              if ready.ok:
                record.phase = rpRestored
                lifecycle.persist(record)
                return (true, "")
              sleepMilliseconds(config.pollS * 1000)
            lastError = "the incumbent did not become ready within the restore budget"
          else:
            lastError = error

    record.lastError = lastError
    lifecycle.persist(record)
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
      # The residency is evaluated by the one shared rule: every
      # required component must be present exactly once and must have
      # reached the state that the policy requires.
      let (residencyReady, residencyProblems) =
        residencySatisfied(config.residencyRequirements, identity.residency.components)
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
        if residencyProblems.len > 0:
          lastDetail["residency_problems"] = %residencyProblems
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
  # The **deployment gate** comes before the lock and before every
  # mutation: a controller that is not the qualified artifact may not
  # touch the incumbent.
  let (gated, why, gateDetail) = deploymentGate(lifecycle)
  if not gated:
    fail("the deployment gate refused the activation: " & why,
         ExitControllerMismatch, gateDetail)
  if not lifecycle.store.acquireLock():
    fail("another lifecycle operation holds the lock " & lifecycle.store.lockPath, ExitLockBusy)
  try:
    var record: RecoveryRecord
    try:
      record = lifecycle.store.loadRecord()
    except ValueError as error:
      # Only a positively established absence of a record permits a new
      # operation. An unreadable, malformed or unknown record blocks it.
      fail("the recovery record cannot be used: " & error.msg,
           ExitRecoveryPending)
    except IOError as error:
      # The record exists and it cannot be read: it is not the absence of
      # an obligation.
      fail("the recovery record cannot be used: " & error.msg,
           ExitRecoveryPending)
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
    # The contract binds the **effective execution configuration** of the
    # persistent service of the incumbent: the digest of the configuration
    # that the service manager really executes. The restoration may only
    # start that unit while the effective configuration still carries this
    # digest, and the contract's own identity covers it.
    let effective = lifecycle.backend.incumbentUnitConfig(record.contract.unit)
    if not effective.known:
      fail("the effective configuration of the persistent service of the incumbent could not " &
           "be established: " & effective.digest, ExitIncumbentUnknown)
    record.contract.unitConfigDigest = effective.digest
    record.contract.identity = contractIdentity(record.contract)
    # The obligation is persisted **before** the incumbent is interrupted,
    # and a persistence that cannot be established ends the operation
    # before anything on the host is mutated.
    try:
      lifecycle.persist(record)
    except IOError as error:
      fail("the recovery obligation could not be persisted: " & error.msg,
           ExitPersistenceFailed)
    try:
      if incumbent == incRunning:
        # The **adoption**: the incumbent must belong to its **own**
        # persistent service before it is interrupted. The restoration
        # restores it under that unit, and the unit is the ownership
        # that survives the end of the controller's unit.
        #
        # The three ownership answers are kept apart. An **unknown**
        # ownership authorises **no** mutation at all: the predecessor
        # collapsed "the ownership could not be established" into "the
        # incumbent is not owned by its own unit", and the adoption then
        # interrupted an incumbent whose ownership nobody had
        # established. A **positively external** ownership is an
        # established fact -- the incumbent runs outside its own unit --
        # and it is interrupted through the **persisted** command of the
        # contract. The **owned** incumbent is interrupted through its
        # own unit.
        let observed = lifecycle.backend.incumbentPidsCommand(record.contract.processMatch)
        var pids: seq[int] = @[]
        if observed.known:
          pids = observed.pids
        let ownership = lifecycle.backend.incumbentUnitOwns(record.contract.unit, pids)
        if ownership.ownership == ovUnknown:
          fail("the ownership of the incumbent could not be established: " & ownership.detail,
               ExitIncumbentUnknown)
        if ownership.ownership == ovExternal:
          # The incumbent runs outside its own unit, and that is
          # established. It is stopped through the **persisted** command
          # of the contract -- the verified command, and not the
          # configuration of the moment -- and the independent
          # persistent service of the incumbent is what restores it
          # later.
          #
          # The predecessor stopped the incumbent, started the unit to
          # establish the ownership, and stopped the unit again: three
          # mutations where one is enough, and the middle one left the
          # incumbent running under the very unit that was then stopped.
          let adoptStop = lifecycle.backend.incumbentStopCommand(record.contract.stop)
          if adoptStop.len > 0:
            fail("the incumbent could not be interrupted: " & adoptStop,
                 ExitIncumbentUnknown)
        else:
          # The incumbent is stopped through **its own unit**, so that
          # the unit is inactive again and the restoration can start it.
          # A stop of the engine alone would leave the unit active, and
          # the restoration would then start nothing.
          let stopError = lifecycle.backend.incumbentUnitStop(record.contract.unit)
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
    except IOError as error:
      # A persistence that fails in the middle of the operation ends it
      # with the very same restoration path as any other failure.
      let (restored, message) = lifecycle.performRestore(
        "the activation could not be persisted: " & error.msg)
      let report = %* {"command": "activate", "ok": false,
                       "operation_id": record.operationId,
                       "error": error.msg, "exit_code": %ExitPersistenceFailed,
                       "restored": %restored, "restore_error": %message}
      report["recovery"] = recordJson(lifecycle.store.loadRecord())
      if not restored:
        return (ExitRollbackFailed, report)
      return (ExitPersistenceFailed, report)
  finally:
    lifecycle.store.releaseLock()

proc restore*(lifecycle: Lifecycle): (int, JsonNode) =
  ## The explicit restoration. It uses the same path as the
  ## reconciliation, and it never resumes a forward activation.
  ##
  ## The lock is acquired with a **bounded wait**: the operation that
  ## triggered this one may still hold it, and an operation that gives
  ## up at once would leave the recovery obligation unexecuted.
  ##
  ## The **deployment gate** comes first: the restoration mutates the
  ## incumbent, and only the qualified artifact may do it.
  let (gated, why, gateDetail) = deploymentGate(lifecycle)
  if not gated:
    fail("the deployment gate refused the restoration: " & why,
         ExitControllerMismatch, gateDetail)
  if not lifecycle.store.acquireLockWithin(lifecycle.config.lockWaitS):
    fail("another lifecycle operation holds the lock " & lifecycle.store.lockPath, ExitLockBusy)
  try:
    var record: RecoveryRecord
    try:
      record = lifecycle.store.loadRecord()
    except ValueError as error:
      fail("the recovery record cannot be used: " & error.msg, ExitRecoveryPending)
    except IOError as error:
      fail("the recovery record cannot be used: " & error.msg, ExitRecoveryPending)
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
  ##
  ## The **deployment gate** comes first: the reconciliation mutates the
  ## incumbent, and only the qualified artifact may do it.
  let (gated, why, gateDetail) = deploymentGate(lifecycle)
  if not gated:
    fail("the deployment gate refused the reconciliation: " & why,
         ExitControllerMismatch, gateDetail)
  if not lifecycle.store.acquireLockWithin(lifecycle.config.lockWaitS):
    fail("another lifecycle operation holds the lock " & lifecycle.store.lockPath, ExitLockBusy)
  try:
    var record: RecoveryRecord
    try:
      record = lifecycle.store.loadRecord()
    except ValueError as error:
      # An unreadable, malformed or unknown record is not an absence of an
      # obligation: the reconciliation cannot decide, and it fails loudly.
      fail("the recovery record cannot be used: " & error.msg, ExitRecoveryPending)
    except IOError as error:
      fail("the recovery record cannot be used: " & error.msg, ExitRecoveryPending)
    if not isUnresolved(record.phase):
      let report = %* {"command": "reconcile", "ok": true, "action": "nothing to reconcile",
                       "recovery": recordJson(record)}
      return (ExitOk, report)

    if record.phase == rpCommitted:
      # The activation was committed, but the **recovery obligation was
      # never discharged**: the incumbent is still down and the contract is
      # still live. The failure of the engine is the trigger, and the
      # incumbent must come back.
      let unit = lifecycle.backend.engineUnitState()
      if unit == engActive:
        let report = %* {"command": "reconcile", "ok": true,
                         "action": "nothing to reconcile: the engine is running",
                         "recovery": recordJson(record)}
        return (ExitOk, report)

    let (restored, message) = lifecycle.performRestore(
      "the reconciliation of the interrupted operation " & record.operationId)
    var report = %* {"command": "reconcile", "ok": restored, "error": %message,
                     "recovery": recordJson(lifecycle.store.loadRecord())}
    if restored:
      report["action"] = %"the incumbent was restored"
      return (ExitOk, report)
    return (ExitRollbackFailed, report)
  finally:
    lifecycle.store.releaseLock()
