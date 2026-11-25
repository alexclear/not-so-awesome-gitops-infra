## The qualification of the lifecycle controller.
##
## The fixture exercises the **real** lifecycle procedures. Only the
## external commands, the clock, the transport and the host observations
## are substituted: the synthetic host keeps its own exclusive resource
## ledger, and every scenario asserts the observable transitions.

import std/[unittest, os, strutils, json, posix, times, sequtils]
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

proc readyIdentity(): EngineIdentity =
  var components = @[ResidencyComponent(name: "experts", reported: true, resident: true),
                      ResidencyComponent(name: "ple", reported: true, resident: true)]
  EngineIdentity(observed: true, loaded: true, model: "qwen3.8-flash-next-iq3_s",
                 maxContext: 131072,
                 residency: ResidencyEvidence(components: components,
                                              serveLockedBytes: 2 shl 30,
                                              servePids: @[777]))

proc newBackend(host: Host): Backend =
  new(result)
  result.incumbentStatus = proc(): IncumbentState = host.incumbentState
  result.incumbentStop = proc(): string =
    host.events.add "incumbentStop"
    host.recordPersistedAtStop = fileExists(host.recordPath)
    host.incumbentState = incStopped
    host.incumbentPids = PidsObservation(known: true, pids: @[])
    if not host.gpuDiscoveryFails:
      host.gpu = GpuLedger(known: true, allocations: @[])
    ""
  result.incumbentStart = proc(): string =
    host.events.add "incumbentStart"
    host.gpuAtIncumbentStart = host.gpu.allocations.len
    if host.incumbentStartError.len > 0:
      return host.incumbentStartError
    host.incumbentState = incRunning
    host.incumbentPids = PidsObservation(known: true, pids: @[4242])
    host.gpu = GpuLedger(known: true, allocations: @[GpuAllocation(pid: 4242, usedMemoryMib: 20000)])
    ""
  result.incumbentPids = proc(): PidsObservation = host.incumbentPids
  result.gpuLedger = proc(): GpuLedger =
    if host.gpuDiscoveryFails:
      return GpuLedger(known: false, error: "nvidia-smi failed")
    host.gpu
  result.engineUnitState = proc(): EngineUnitState = host.engineUnit
  result.engineStart = proc(): string =
    host.events.add "engineStart"
    if host.engineStartError.len > 0:
      return host.engineStartError
    host.engineUnit = engActive
    host.enginePids = PidsObservation(known: true, pids: @[777])
    host.gpu = GpuLedger(known: true, allocations: @[GpuAllocation(pid: 777, usedMemoryMib: 20000)])
    ""
  result.engineStop = proc(): string =
    host.events.add "engineStop"
    host.engineUnit = engInactive
    host.enginePids = PidsObservation(known: true, pids: @[])
    if not host.gpuDiscoveryFails:
      host.gpu = GpuLedger(known: true, allocations: @[])
    ""
  result.enginePids = proc(): PidsObservation = host.enginePids
  result.engineIdentity = proc(): EngineIdentity =
    host.identityCalls += 1
    if host.identityCalls <= host.identityDelay:
      return EngineIdentity(observed: true, loaded: false, model: "qwen3.8-flash-next-iq3_s",
                             maxContext: 131072,
                             residency: ResidencyEvidence(components: @[]))
    host.identity
  result.engineInference = proc(): InferenceOutcome = host.inference
  result.artifactState = proc(): ArtifactState = host.artifact

proc newConfig(stateDir: string): Config =
  result.stateDir = stateDir
  result.engineUnit = "basalt"
  result.reconcileUnit = "basalt-reconcile"
  result.incumbentControl = "/opt/strata/strata.py"
  result.incumbentPython = "/opt/strata/python"
  result.incumbentProfile = "launch-iq3_s-128k"
  result.engineModel = "qwen3.8-flash-next-iq3_s"
  result.engineExpectedContext = 131072
  result.residencyComponents = @["experts", "ple"]
  result.stopTimeoutS = 2
  result.restoreTimeoutS = 4
  result.loadTimeoutS = 4
  result.maxRestoreAttempts = 2
  result.pollS = 1
  result.commandTimeoutS = 5
  result.httpTimeoutMs = 1000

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

  test "the validation reports the problems of the configuration":
    let directory = temporaryDirectory("validate")
    let host = newHost()
    var config = newConfig(directory)
    config.engineExpectedContext = 0
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) == ExitUsage
    check host.events.len == 0
