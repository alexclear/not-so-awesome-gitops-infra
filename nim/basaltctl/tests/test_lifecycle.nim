## The qualification of the lifecycle controller.
##
## The fixture exercises the **real** lifecycle procedures. Only the
## external commands, the clock, the transport and the host observations
## are substituted: the synthetic host keeps its own exclusive resource
## ledger, and every scenario asserts the observable transitions.

import std/[unittest, os, strutils, posix, sequtils, json]
import ../src/model
import ../src/lifecycle
import ../src/store
import ../src/backend
import ../src/util

type
  Host = ref object
    incumbentState: IncumbentState
    incumbentPids: PidsObservation
    gpu: GpuLedger
    engineUnit: EngineUnitState
    enginePids: PidsObservation
    identity: EngineIdentity
    inference: InferenceOutcome
    artifact: ArtifactState
    events: seq[string]
    engineStartError: string
    incumbentStartError: string
    identityDelay: int
    identityCalls: int
    recordPath: string
    recordPersistedAtStop: bool
    gpuAtIncumbentStart: int
    gpuDiscoveryFails: bool
    lastStopArgv: seq[string]
    lastStartArgv: seq[string]
    lastStatusArgv: seq[string]
    lastProcessPattern: string
    engineDiscoveryUnknown: bool
    engineAllocationRemains: bool
    identityLog: string
    statusPayload: JsonNode

proc newHost(): Host =
  new(result)
  result.incumbentState = incRunning
  result.incumbentPids = PidsObservation(known: true, pids: @[4242])
  result.gpu = GpuLedger(known: true, allocations: @[GpuAllocation(pid: 4242, usedMemoryMib: 20000)])
  result.engineUnit = engInactive
  result.enginePids = PidsObservation(known: true, pids: @[])
  result.identity = EngineIdentity(observed: false, error: "the engine is not running")
  result.inference = InferenceOutcome(ok: false, status: 0, detail: "no engine")
  result.artifact = ArtifactState(present: true, verified: true, size: 1024,
                                  sha256: repeat("0", 64), reason: "verified")
  result.identityDelay = 0

proc residencyPolicy(): seq[string] =
  ## The rendered policy of the role: five components, each of them with
  ## the state that it must reach.
  @["experts_gpu=resident", "experts_ram=resident", "experts_file=absent",
    "ple_ram=resident", "ple_direct=absent"]

proc readyIdentity(): EngineIdentity =
  var components = @[ResidencyComponent(name: "experts_gpu", reported: true, resident: true,
                                         state: bsResident, requirement: "resident"),
                      ResidencyComponent(name: "experts_ram", reported: true, resident: true,
                                         state: bsResident, requirement: "resident"),
                      ResidencyComponent(name: "experts_file", reported: true, resident: false,
                                         state: bsNotResident, requirement: "absent"),
                      ResidencyComponent(name: "ple_ram", reported: true, resident: true,
                                         state: bsResident, requirement: "resident"),
                      ResidencyComponent(name: "ple_direct", reported: true, resident: false,
                                         state: bsNotResident, requirement: "absent")]
  EngineIdentity(observed: true, loaded: true, model: "qwen3.8-flash-next-iq3_s",
                 maxContext: 131072,
                 residency: ResidencyEvidence(components: components,
                                              serveLockedBytes: 2 shl 30,
                                              servePids: @[777]))

proc newConfig(stateDir: string): Config =
  result.stateDir = stateDir
  result.engineUnit = "basalt"
  result.reconcileUnit = "basalt-reconcile"
  result.incumbentControl = "/opt/strata/strata.py"
  result.incumbentPython = "/opt/strata/python"
  result.incumbentProfile = "launch-iq3_s-128k"
  result.incumbentProcessMatch = "strata --serve"
  result.engineModel = "qwen3.8-flash-next-iq3_s"
  result.engineExpectedContext = 131072
  result.residencyComponents = residencyPolicy()
  result.residencyRequirements = residencyRequirements(result.residencyComponents)
  result.lockWaitS = 5
  result.stopTimeoutS = 2
  result.restoreTimeoutS = 4
  result.loadTimeoutS = 4
  result.maxRestoreAttempts = 2
  result.pollS = 1
  result.commandTimeoutS = 5
  result.httpTimeoutMs = 1000

proc newBackend(host: Host): Backend =
  var policy = newConfig("")
  policy.residencyComponents = residencyPolicy()
  policy.residencyRequirements = residencyRequirements(policy.residencyComponents)
  new(result)
  result.incumbentStatus = proc(): IncumbentState = host.incumbentState
  result.incumbentStatusCommand = proc(argv: seq[string]): IncumbentState =
    host.lastStatusArgv = argv
    host.incumbentState
  result.incumbentPidsCommand = proc(pattern: string): PidsObservation =
    host.lastProcessPattern = pattern
    host.incumbentPids
  result.incumbentStopCommand = proc(argv: seq[string]): string =
    host.events.add "incumbentStop"
    host.recordPersistedAtStop = fileExists(host.recordPath)
    host.lastStopArgv = argv
    host.incumbentState = incStopped
    host.incumbentPids = PidsObservation(known: true, pids: @[])
    if not host.gpuDiscoveryFails:
      # The engine releases **its own** allocations; the allocations of
      # the other processes are not its, and they stay.
      var kept: seq[GpuAllocation] = @[]
      for allocation in host.gpu.allocations:
        if allocation.pid != 4242:
          kept.add allocation
      host.gpu = GpuLedger(known: true, allocations: kept)
    ""
  result.incumbentStartCommand = proc(argv: seq[string]): string =
    host.events.add "incumbentStart"
    host.lastStartArgv = argv
    host.gpuAtIncumbentStart = host.gpu.allocations.len
    if host.incumbentStartError.len > 0:
      return host.incumbentStartError
    if host.gpu.allocations.len > 0:
      # The card is already held: the mutation is refused at the point
      # of the mutation, and not afterwards.
      return "the card is held by the process " & $host.gpu.allocations[0].pid
    host.incumbentState = incRunning
    host.incumbentPids = PidsObservation(known: true, pids: @[4242])
    # The incumbent takes its own allocation; the allocations of the
    # other processes are not its, and they stay.
    var allocations = host.gpu.allocations
    allocations.add GpuAllocation(pid: 4242, usedMemoryMib: 20000)
    host.gpu = GpuLedger(known: true, allocations: allocations)
    ""
  result.incumbentPids = proc(): PidsObservation = host.incumbentPids
  result.gpuLedger = proc(): GpuLedger =
    if host.gpuDiscoveryFails:
      return GpuLedger(known: false, error: "nvidia-smi failed")
    host.gpu
  result.engineUnitState = proc(): EngineUnitState =
    if host.engineDiscoveryUnknown:
      return engUnknown
    host.engineUnit
  result.engineStart = proc(): string =
    host.events.add "engineStart"
    if host.engineStartError.len > 0:
      return host.engineStartError
    if host.gpu.allocations.len > 0:
      # The card is already held: the mutation is refused at the point
      # of the mutation, and not afterwards.
      return "the card is held by the process " & $host.gpu.allocations[0].pid
    host.engineUnit = engActive
    host.enginePids = PidsObservation(known: true, pids: @[777])
    host.gpu = GpuLedger(known: true, allocations: @[GpuAllocation(pid: 777, usedMemoryMib: 20000)])
    ""
  result.engineStop = proc(): string =
    host.events.add "engineStop"
    host.engineUnit = engInactive
    host.enginePids = PidsObservation(known: true, pids: @[])
    if not host.gpuDiscoveryFails:
      # The engine releases **its own** allocations; the allocations of
      # the other processes are not its, and they stay.
      var kept: seq[GpuAllocation] = @[]
      if not host.engineAllocationRemains:
        for allocation in host.gpu.allocations:
          if allocation.pid != 777:
            kept.add allocation
        host.gpu = GpuLedger(known: true, allocations: kept)
    ""
  result.enginePids = proc(): PidsObservation =
    if host.engineDiscoveryUnknown:
      return PidsObservation(known: false, error: "the engine's processes could not be discovered")
    host.enginePids
  result.engineIdentity = proc(): EngineIdentity =
    host.identityCalls += 1
    if host.identityCalls <= host.identityDelay:
      return EngineIdentity(observed: true, loaded: false, model: "qwen3.8-flash-next-iq3_s",
                             maxContext: 131072,
                             residency: ResidencyEvidence(components: @[]))
    if host.identityLog.len > 0:
      # The production path: the extraction of the status surface, the
      # evidence of the engine's own log and the merger.
      var identity = host.identity
      identity.residency.components = residencyComponents(host.statusPayload, policy,
                                                          host.identityLog, true, 0.0)
      return identity
    host.identity
  result.engineInference = proc(): InferenceOutcome = host.inference
  result.artifactState = proc(): ArtifactState = host.artifact

proc temporaryDirectory(name: string): string =
  let base = getTempDir() / ("basaltctl-" & name & "-" & $getCurrentProcessId())
  createDir(base)
  base

proc activateCode(lifecycle: Lifecycle): int =
  ## The exit code of the activation, whether it failed loudly or not.
  try:
    let (code, _) = lifecycle.activate()
    code
  except LifecycleError as error:
    error.exitCode

proc restoreCode(lifecycle: Lifecycle): int =
  try:
    let (code, _) = lifecycle.restore()
    code
  except LifecycleError as error:
    error.exitCode

proc reconcileCode(lifecycle: Lifecycle): int =
  try:
    let (code, _) = lifecycle.reconcile()
    code
  except LifecycleError as error:
    error.exitCode

proc persistedContractIsPresent(path: string): bool =
  fileExists(path)

suite "the lifecycle of the Basalt engine":
  test "the incumbent's vocabulary is matched exactly":
    check parseIncumbentState("runtime status: ready") == incRunning
    check parseIncumbentState("runtime status: stopped") == incStopped
    check parseIncumbentState("not running") == incStopped
    check parseIncumbentState("not ready") == incUnknown
    check parseIncumbentState("runtime status: starting") == incUnknown
    check parseIncumbentState("runtime status: failed") == incUnknown
    check parseIncumbentState("") == incUnknown

  test "a failed GPU discovery is not an empty ledger":
    let ledger = parseGpuLedger("1234, 20000\nnot a line\n")
    check not ledger.known
    let good = parseGpuLedger("1234, 20000\n")
    check good.known
    check good.allocations.len == 1

  test "a successful asynchronous activation commits the operation":
    let directory = temporaryDirectory("activate")
    let host = newHost()
    host.identity = readyIdentity()
    host.identityDelay = 1
    host.inference = InferenceOutcome(ok: true, status: 200, detail: "answered")
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    host.recordPath = lifecycle.store.recordPath
    let code = activateCode(lifecycle)
    check code == ExitOk
    check host.events[0] == "incumbentStop"
    check host.events.contains("engineStart")
    check host.events.find("incumbentStop") < host.events.find("engineStart")
    check host.recordPersistedAtStop
    let record = lifecycle.store.loadRecord()
    check record.phase == rpCommitted
    check record.operationId.len > 0
    check record.contract.start.len > 0

  test "an interruption after the incumbent's shutdown is reconciled":
    let directory = temporaryDirectory("interrupt-stop")
    let host = newHost()
    host.incumbentState = incStopped
    host.incumbentPids = PidsObservation(known: true, pids: @[])
    host.gpu = GpuLedger(known: true, allocations: @[])
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    # the operation was interrupted: its contract and its identity survive
    var record = RecoveryRecord(operationId: "interrupted-operation", phase: rpIncumbentStopped,
                                contract: contractOf(config), createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 0,
                                reason: "the operation was interrupted", lastError: "")
    lifecycle.store.saveRecord(record)
    let code = reconcileCode(lifecycle)
    check code == ExitOk
    check host.events.contains("incumbentStart")
    check not host.events.contains("engineStart")
    let restored = lifecycle.store.loadRecord()
    check restored.phase == rpRestored
    check restored.operationId == "interrupted-operation"
    check restored.contract.start.len > 0

  test "an interruption during the loading of the engine restores the incumbent":
    let directory = temporaryDirectory("interrupt-load")
    let host = newHost()
    host.identity = readyIdentity()
    host.identityDelay = 1000
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    let code = activateCode(lifecycle)
    check code == ExitReadinessFailed
    check host.events.contains("incumbentStart")
    let record = lifecycle.store.loadRecord()
    check record.phase == rpRestored
    check record.attempts >= 1

  test "a recovery while the engine is active releases the engine first":
    let directory = temporaryDirectory("recover-active")
    let host = newHost()
    host.engineUnit = engActive
    host.enginePids = PidsObservation(known: true, pids: @[777])
    host.gpu = GpuLedger(known: true, allocations: @[GpuAllocation(pid: 777, usedMemoryMib: 20000)])
    host.incumbentState = incStopped
    host.incumbentPids = PidsObservation(known: true, pids: @[])
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    var record = RecoveryRecord(operationId: "interrupted-operation", phase: rpEngineStarted,
                                contract: contractOf(config), createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 0,
                                reason: "the operation was interrupted", lastError: "")
    lifecycle.store.saveRecord(record)
    let code = reconcileCode(lifecycle)
    check code == ExitOk
    check host.events.find("engineStop") < host.events.find("incumbentStart")
    check host.gpuAtIncumbentStart == 0
    check not host.events.contains("engineStart")

  test "a failed GPU discovery keeps the restoration unresolved":
    let directory = temporaryDirectory("gpu-failure")
    let host = newHost()
    host.gpuDiscoveryFails = true
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    let code = activateCode(lifecycle)
    check code == ExitRollbackFailed
    let record = lifecycle.store.loadRecord()
    check record.phase == rpFailed
    check record.operationId.len > 0
    check record.contract.start.len > 0
    check record.lastError.len > 0
    check not host.events.contains("engineStart")

  test "an unresolved restoration forbids the next activation":
    let directory = temporaryDirectory("unresolved")
    let host = newHost()
    host.gpuDiscoveryFails = true
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) == ExitRollbackFailed
    let stopsBefore = host.events.count("incumbentStop")
    check activateCode(lifecycle) == ExitRecoveryPending
    check host.events.count("incumbentStop") == stopsBefore
    let record = lifecycle.store.loadRecord()
    check record.phase == rpFailed
    check record.contract.stop.len > 0

  test "a concurrent entry point is refused":
    let directory = temporaryDirectory("concurrent")
    let host = newHost()
    host.identity = readyIdentity()
    host.inference = InferenceOutcome(ok: true, status: 200, detail: "answered")
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    host.recordPath = lifecycle.store.recordPath
    var childStatus: cint = 0
    let pid = posix.fork()
    if pid == 0:
      # the child holds the exclusive lock for a moment
      let fd = posix.open(lifecycle.store.lockPath.cstring, posix.O_RDWR or posix.O_CREAT, 0o600)
      discard posix.lockf(fd, 1.cint, 0)
      sleep(2500)
      quit(0)
    sleep(500)
    let code = activateCode(lifecycle)
    check code == ExitLockBusy
    discard posix.kill(pid, posix.SIGKILL)
    discard posix.waitpid(pid, childStatus, 0)

  test "an invalid incumbent status authorises nothing":
    let directory = temporaryDirectory("unknown-status")
    let host = newHost()
    host.incumbentState = incUnknown
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    let code = activateCode(lifecycle)
    check code == ExitIncumbentUnknown
    check host.events.len == 0
    check not fileExists(lifecycle.store.recordPath)

  test "a mismatched model pack halts the activation":
    let directory = temporaryDirectory("artifact")
    let host = newHost()
    host.artifact = ArtifactState(present: true, verified: false, size: 1024,
                                  sha256: repeat("1", 64), reason: "the model pack has the digest 1")
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) == ExitArtifactMismatch
    check host.events.len == 0
    check not fileExists(lifecycle.store.recordPath)

  test "the death of the controller after the incumbent's shutdown is recovered":
    # The controller died between the shutdown of the incumbent and the
    # start of the engine. Nothing of the operation is left but its durable
    # record, and the reconciliation is the only path that can discharge it.
    let directory = temporaryDirectory("controller-death")
    let host = newHost()
    host.incumbentState = incStopped
    host.incumbentPids = PidsObservation(known: true, pids: @[])
    host.gpu = GpuLedger(known: true, allocations: @[])
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    var record = RecoveryRecord(operationId: "dead-controller", phase: rpIncumbentStopped,
                                contract: contractOf(config), createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 0,
                                reason: "the controller died", lastError: "")
    lifecycle.store.saveRecord(record)
    let code = reconcileCode(lifecycle)
    check code == ExitOk
    check host.events.contains("incumbentStart")
    check not host.events.contains("engineStart")
    let restored = lifecycle.store.loadRecord()
    check restored.phase == rpRestored
    check restored.operationId == "dead-controller"

  test "the failure of the engine after a committed activation restores the incumbent":
    # A committed activation is a committed *activation*, not a discharged
    # *obligation*: while the engine replaces the incumbent, the contract
    # must remain usable, and the failure of the engine must bring the
    # incumbent back.
    let directory = temporaryDirectory("committed-failure")
    let host = newHost()
    host.identity = readyIdentity()
    host.inference = InferenceOutcome(ok: true, status: 200, detail: "answered")
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) == ExitOk
    check lifecycle.store.loadRecord().phase == rpCommitted
    # the engine fails an hour later
    host.engineUnit = engFailed
    host.enginePids = PidsObservation(known: true, pids: @[])
    host.gpu = GpuLedger(known: true, allocations: @[])
    let code = reconcileCode(lifecycle)
    check code == ExitOk
    check host.events.contains("incumbentStart")
    let restored = lifecycle.store.loadRecord()
    check restored.phase == rpRestored
    check restored.contract.start.len > 0

  test "a persistence that cannot be established forbids the mutation of the incumbent":
    # The record cannot be written: the operation must end before the
    # incumbent is interrupted.
    let directory = temporaryDirectory("persistence")
    createDir(directory / "recovery.json.partial")
    let host = newHost()
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) == ExitPersistenceFailed
    check host.events.len == 0
    check not fileExists(lifecycle.store.recordPath)

  test "an unknown or unreadable recovery record blocks the activation":
    let directory = temporaryDirectory("unknown-record")
    let host = newHost()
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    writeFile(lifecycle.store.recordPath, "{\"phase\": \"SOMETHING_ELSE\"}")
    check activateCode(lifecycle) == ExitRecoveryPending
    check host.events.len == 0
    writeFile(lifecycle.store.recordPath, "{ this is not a document")
    check activateCode(lifecycle) == ExitRecoveryPending
    check host.events.len == 0

  test "a configuration drift cannot change the target of the restoration":
    let directory = temporaryDirectory("drift")
    let host = newHost()
    host.incumbentState = incStopped
    host.incumbentPids = PidsObservation(known: true, pids: @[])
    host.gpu = GpuLedger(known: true, allocations: @[])
    let config = newConfig(directory)
    var contract = contractOf(config)
    contract.start = @["/opt/other/python", "strata.py", "runtime", "start",
                        "--profile", "the-persisted-profile"]
    contract.identity = contractIdentity(contract)
    var record = RecoveryRecord(operationId: "drifted-operation", phase: rpIncumbentStopped,
                                contract: contract, createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 0,
                                reason: "the operation was interrupted", lastError: "")
    let lifecycle = newLifecycle(config, newBackend(host))
    lifecycle.store.saveRecord(record)
    # the configuration changes after the interruption
    var drifted = config
    drifted.incumbentProfile = "the-drifted-profile"
    let driftedLifecycle = newLifecycle(drifted, newBackend(host))
    check reconcileCode(driftedLifecycle) == ExitOk
    check host.lastStartArgv == contract.start
    check host.lastStartArgv != contractOf(drifted).start

  test "the restoration attempts remain bounded":
    let directory = temporaryDirectory("bounded")
    let host = newHost()
    host.gpuDiscoveryFails = true
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) == ExitRollbackFailed
    let record = lifecycle.store.loadRecord()
    check record.phase == rpFailed
    check record.attempts <= config.maxRestoreAttempts

  test "a failed discovery does not authorise the release of the resource":
    let directory = temporaryDirectory("discovery")
    let host = newHost()
    host.gpuDiscoveryFails = true
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) == ExitRollbackFailed
    check not host.events.contains("engineStart")
    check not host.events.contains("incumbentStart")

  test "the SSD-backed generation does not qualify as RAM residency":
    # The negative witness: the preserved start-up log of the pinned
    # release reads the table from the drive, and the experts come from
    # the model file. The row count of the table proves nothing, and the
    # drive's keep-alive is the engine's own contradiction of a RAM
    # backing.
    let directory = temporaryDirectory("residency-ssd")
    let logPath = directory / "engine.log"
    writeFile(logPath, """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: the SSD is kept awake while rows are read: one page of the table after 40 ms without a read, until 60 s after the last request
basalt generate: PLE on, table 320001536 rows of /opt/basalt/models/Qwen3.8-FN-IQ3_S.basalt
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
basalt generate: pre-filled 4803 of 4803 slots from the profile (9879 MB, read in the start's pass; slot 0 verified after it)
basalt generate: experts via mmap (--mmap-experts)
basalt: FileExpertSource: allocating 47.57 GiB page-locked cache complement
""")
    let specs = @["experts_gpu=resident", "experts_ram=resident", "experts_file=absent",
                  "ple_ram=resident", "ple_direct=absent"]
    let components = residencyFromLog(logPath, residencyRequirements(specs))
    check components.len == 5
    for component in components:
      case component.name
      of "ple_ram":
        check component.reported
        check component.state == bsNotResident
        check component.evidence.contains("read from the drive")
      of "ple_direct":
        check component.reported
        check component.state == bsResident
      of "experts_file":
        check component.reported
        check component.state == bsResident
        check component.evidence.contains("model file")
      of "experts_gpu":
        check component.reported
        check component.state == bsResident
      of "experts_ram":
        check component.reported
        check component.state == bsIndeterminate
        check component.evidence.contains("announced")
      else:
        discard

  test "a RAM-backed generation qualifies":
    let directory = temporaryDirectory("residency-ram")
    let logPath = directory / "engine.log"
    writeFile(logPath, """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: expert arena: 51 layers, 12 GiB of pinned RAM
basalt generate: loaded 51.31 GiB at 1.20 GiB/s
basalt generate: PLE table locked in RAM (--ple-io ram) in 374.2 s
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
basalt generate: pre-filled 4803 of 4803 slots from the profile (9879 MB, read in the start's pass; slot 0 verified after it)
""")
    let specs = @["experts_gpu=resident", "experts_ram=resident", "experts_file=absent",
                  "ple_ram=resident", "ple_direct=absent"]
    let components = residencyFromLog(logPath, residencyRequirements(specs))
    for component in components:
      case component.name
      of "ple_ram":
        check component.reported
        check component.state == bsResident
      of "ple_direct":
        check component.reported
        check component.state == bsNotResident
      of "experts_ram":
        check component.reported
        check component.state == bsResident
      of "experts_file":
        check component.reported
        check component.state == bsNotResident
      of "experts_gpu":
        check component.reported
        check component.state == bsResident
      else:
        discard

  test "the generations of the engine's log are not combined":
    # The old generation says RAM; the current one says the drive. The
    # current generation is the only evidence, and its explicit negative
    # is never overridden by the historical positive.
    let directory = temporaryDirectory("residency-generations")
    let logPath = directory / "engine.log"
    writeFile(logPath, """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: PLE table locked in RAM (--ple-io ram) in 374.2 s
basalt generate: expert arena: 51 layers, 12 GiB of pinned RAM
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: the SSD is kept awake while rows are read: one page of the table after 40 ms without a read, until 60 s after the last request
basalt generate: PLE on, table 320001536 rows of /opt/basalt/models/Qwen3.8-FN-IQ3_S.basalt
""")
    let components = residencyFromLog(logPath, residencyRequirements(@["ple_ram=resident", "experts_ram=resident"]))
    for component in components:
      case component.name
      of "ple_ram":
        check component.state == bsNotResident
      of "experts_ram":
        check component.state == bsIndeterminate
      else:
        discard

  test "an absent start-up log establishes no residency":
    let directory = temporaryDirectory("residency-absent")
    let components = residencyFromLog(directory / "engine.log",
                                       residencyRequirements(@["experts_gpu=resident", "ple_ram=resident"]))
    check components.len == 2
    for component in components:
      check not component.reported
      check component.state == bsIndeterminate
      check not component.resident

  test "an empty or malformed recovery record blocks the activation":
    let directory = temporaryDirectory("record-authority")
    let host = newHost()
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    for content in ["{}", "{\"operation_id\": \"x\"}",
                    "{\"phase\": null, \"operation_id\": \"x\"}",
                    "{\"phase\": 7, \"operation_id\": \"x\"}",
                    "{\"phase\": \"WHAT\", \"operation_id\": \"x\"}"]:
      writeFile(lifecycle.store.recordPath, content)
      check activateCode(lifecycle) == ExitRecoveryPending
      check host.events.len == 0

  test "a contract whose digest does not match its content blocks the activation":
    let directory = temporaryDirectory("record-digest")
    let host = newHost()
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    var record = RecoveryRecord(operationId: "tampered", phase: rpIncumbentStopped,
                                contract: contractOf(config), createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 0,
                                reason: "tampered", lastError: "")
    lifecycle.store.saveRecord(record)
    let text = readFile(lifecycle.store.recordPath)
    writeFile(lifecycle.store.recordPath, text.replace(contractOf(config).identity,
                                                       repeat("0", 64)))
    check activateCode(lifecycle) == ExitRecoveryPending
    check host.events.len == 0

  test "an unreadable recovery record blocks the activation":
    let directory = temporaryDirectory("record-unreadable")
    let host = newHost()
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    var record = RecoveryRecord(operationId: "unreadable", phase: rpIncumbentStopped,
                                contract: contractOf(config), createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 0,
                                reason: "unreadable", lastError: "")
    lifecycle.store.saveRecord(record)
    discard posix.chmod(lifecycle.store.recordPath.cstring, 0)
    check activateCode(lifecycle) == ExitRecoveryPending
    check host.events.len == 0
    discard posix.chmod(lifecycle.store.recordPath.cstring, 0o600)

  test "an unexpected object at the record path blocks the activation":
    let directory = temporaryDirectory("record-object")
    let host = newHost()
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    createDir(lifecycle.store.recordPath)
    check activateCode(lifecycle) == ExitRecoveryPending
    check host.events.len == 0

  test "the reconciliation waits for the lock of the activation":
    # The service manager starts the reconciliation while the activation
    # still holds the lock. The reconciliation must wait for it: an
    # operation that gives up at once would leave the recovery
    # obligation unexecuted.
    let directory = temporaryDirectory("lock-race")
    let host = newHost()
    host.incumbentState = incStopped
    host.incumbentPids = PidsObservation(known: true, pids: @[])
    host.gpu = GpuLedger(known: true, allocations: @[])
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    var record = RecoveryRecord(operationId: "locked", phase: rpIncumbentStopped,
                                contract: contractOf(config), createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 0,
                                reason: "the activation holds the lock", lastError: "")
    lifecycle.store.saveRecord(record)
    var childStatus: cint = 0
    let pid = posix.fork()
    if pid == 0:
      let fd = posix.open(lifecycle.store.lockPath.cstring, posix.O_RDWR or posix.O_CREAT, 0o600)
      discard posix.lockf(fd, 1.cint, 0)
      sleep(2500)
      quit(0)
    sleep(500)
    let code = reconcileCode(lifecycle)
    check code == ExitOk
    check host.events.contains("incumbentStart")
    discard posix.kill(pid, posix.SIGKILL)
    discard posix.waitpid(pid, childStatus, 0)

  test "a healthy incumbent that owns the GPU allocations is already restored":
    # A restored Strata may legitimately hold the card. The restoration
    # does not require an empty ledger: it requires the **absence** of
    # the engine and the positive attribution of the allocations.
    let directory = temporaryDirectory("idempotent-restore")
    let host = newHost()
    host.incumbentState = incRunning
    host.incumbentPids = PidsObservation(known: true, pids: @[4242])
    host.gpu = GpuLedger(known: true, allocations: @[GpuAllocation(pid: 4242, usedMemoryMib: 20000)])
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    var record = RecoveryRecord(operationId: "healthy", phase: rpIncumbentStopped,
                                contract: contractOf(config), createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 0,
                                reason: "the incumbent was never stopped", lastError: "")
    lifecycle.store.saveRecord(record)
    let code = reconcileCode(lifecycle)
    check code == ExitOk
    check not host.events.contains("incumbentStart")
    let restored = lifecycle.store.loadRecord()
    check restored.phase == rpRestored

  test "an allocation that does not belong to the incumbent is not a restoration":
    let directory = temporaryDirectory("foreign-allocation")
    let host = newHost()
    host.incumbentState = incRunning
    host.incumbentPids = PidsObservation(known: true, pids: @[4242])
    host.gpu = GpuLedger(known: true, allocations: @[GpuAllocation(pid: 9999, usedMemoryMib: 20000)])
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    var record = RecoveryRecord(operationId: "foreign", phase: rpIncumbentStopped,
                                contract: contractOf(config), createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 0,
                                reason: "a foreign process holds the card", lastError: "")
    lifecycle.store.saveRecord(record)
    check reconcileCode(lifecycle) == ExitRollbackFailed
    # the allocation of a foreign process forbids the start: the
    # incumbent is never started
    check not host.events.contains("incumbentStart")
    let restored = lifecycle.store.loadRecord()
    check restored.phase == rpFailed

  test "the extraction, the merger and the readiness gate speak one policy":
    # The defect: the production extraction used the literal
    # specification ("experts_gpu=resident") as the name of the
    # component, so the merger never matched the evidence of the log
    # ("experts_gpu") and the malformed entries survived into the
    # readiness gate.
    let directory = temporaryDirectory("residency-integration")
    let logPath = directory / "engine.log"
    writeFile(logPath, """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: expert arena: 51 layers, 12 GiB of pinned RAM
basalt generate: PLE table locked in RAM (--ple-io ram) in 374.2 s
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
basalt generate: pre-filled 4803 of 4803 slots from the profile (9879 MB, read in the start's pass; slot 0 verified after it)
""")
    var policy = newConfig(directory)
    policy.residencyComponents = residencyPolicy()
    policy.residencyRequirements = residencyRequirements(policy.residencyComponents)
    let payload = %* {"loaded": true, "model": "qwen3.8-flash-next-iq3_s",
                       "context": {"max_positions": 131072}}
    let components = residencyComponents(payload, policy, logPath, true, 0.0)
    check components.len == policy.residencyRequirements.len
    var names: seq[string] = @[]
    for component in components:
      names.add component.name
    for requirement in policy.residencyRequirements:
      check requirement.name in names
      check names.count(requirement.name) == 1
    let (satisfied, problems) = residencySatisfied(policy.residencyRequirements, components)
    check satisfied
    check problems.len == 0

  test "a RAM-backed generation passes the complete readiness gate":
    # Not merely the parser: the whole gate -- the identity, the
    # context, the residency and the authenticated inference -- must
    # accept the generation, and the activation must commit.
    let directory = temporaryDirectory("readiness-gate")
    let logPath = directory / "engine.log"
    writeFile(logPath, """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: expert arena: 51 layers, 12 GiB of pinned RAM
basalt generate: PLE table locked in RAM (--ple-io ram) in 374.2 s
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
basalt generate: pre-filled 4803 of 4803 slots from the profile (9879 MB, read in the start's pass; slot 0 verified after it)
""")
    let host = newHost()
    host.identity = readyIdentity()
    host.identityLog = logPath
    host.statusPayload = %* {"loaded": true, "model": "qwen3.8-flash-next-iq3_s",
                             "context": {"max_positions": 131072}}
    host.inference = InferenceOutcome(ok: true, status: 200, detail: "answered")
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) == ExitOk
    check lifecycle.store.loadRecord().phase == rpCommitted

  test "an unknown discovery forbids the start of the incumbent":
    let directory = temporaryDirectory("unknown-discovery")
    let host = newHost()
    host.engineDiscoveryUnknown = true
    host.incumbentState = incStopped
    host.incumbentPids = PidsObservation(known: true, pids: @[])
    host.gpu = GpuLedger(known: true, allocations: @[])
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    var record = RecoveryRecord(operationId: "unknown-discovery", phase: rpIncumbentStopped,
                                contract: contractOf(config), createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 0,
                                reason: "the discovery is unknown", lastError: "")
    lifecycle.store.saveRecord(record)
    check reconcileCode(lifecycle) == ExitRollbackFailed
    check not host.events.contains("incumbentStart")
    check lifecycle.store.loadRecord().phase == rpFailed

  test "a residual allocation forbids the start of the incumbent":
    let directory = temporaryDirectory("residual-allocation")
    let host = newHost()
    host.engineAllocationRemains = true
    host.incumbentState = incStopped
    host.incumbentPids = PidsObservation(known: true, pids: @[])
    host.gpu = GpuLedger(known: true, allocations: @[GpuAllocation(pid: 777, usedMemoryMib: 20000)])
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    var record = RecoveryRecord(operationId: "residual", phase: rpEngineStarted,
                                contract: contractOf(config), createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 0,
                                reason: "the engine's allocation survives", lastError: "")
    lifecycle.store.saveRecord(record)
    check reconcileCode(lifecycle) == ExitRollbackFailed
    check not host.events.contains("incumbentStart")
    check lifecycle.store.loadRecord().phase == rpFailed

  test "the validation reports the problems of the configuration":
    let directory = temporaryDirectory("validate")
    let host = newHost()
    var config = newConfig(directory)
    config.engineExpectedContext = 0
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) == ExitUsage
    check host.events.len == 0
