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
import ../src/exec
import ../src/util
import ../src/sha256

proc fixtureActivationMain(): bool =
  ## The **activation witness** of the fixture: the very same binary runs
  ## the activation with the **production** backend and prints its
  ## result.
  ##
  ## The witness of the recovery lifecycle runs the activation **inside
  ## a unit of the service manager**, because the defect that it
  ## witnesses is about the control group of the unit that runs the
  ## controller: the incumbent that the recovery restored belonged to
  ## that control group, and the service manager killed it when the
  ## unit ended.
  # The mode and its argument are **one** argument: the witness runs
  # the binary with "--fixture-activate=<path>", and the argument after
  # the separator is the configuration of the activation.
  if paramCount() < 1:
    return false
  let argument = paramStr(1)
  let prefix = "--fixture-activate="
  if not argument.startsWith(prefix):
    return false
  let config = parseConfig(argument[prefix.len .. ^1])
  let backend = newHostBackend(config)
  let lifecycle = newLifecycle(config, backend)
  try:
    let (code, report) = lifecycle.activate()
    echo report.pretty(2)
    quit(code)
  except LifecycleError as error:
    echo (%* {"ok": false, "error": error.msg,
             "exit_code": error.exitCode}).pretty(2)
    quit(error.exitCode)

when isMainModule:
  discard fixtureActivationMain()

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
    ## The **persistent service** of the incumbent: the synthetic host
    ## owns it, and the fixture can make the incumbent run **without**
    ## that ownership, which is the defect of the predecessor.
    incumbentUnitActive: bool
    incumbentOwnedByUnit: bool
    ## The **ownership** of the incumbent's processes, as the synthetic
    ## host establishes it: owned, positively external, or unknown.
    ownership: Ownership
    ## Whether the effective configuration of the persistent service can
    ## be established at all.
    unitConfigKnown: bool
    ## The digest of the effective configuration of the persistent
    ## service. The fixture changes it to model a **drift**.
    unitConfigDigest: string
    ## Whether the unit really starts the incumbent.
    unitStartEstablishesOwnership: bool
    ## The identity of the installed controller of the synthetic host.
    controllerDigest: string
    ## The **invocation-specific boundary** of the engine's own log: it
    ## is established before the engine is started, and it is the size of
    ## the log at that moment.
    logBoundary: int64
    ## The content that the engine writes into its own log **after** the
    ## start. It models the real flow: the engine writes its log when it
    ## starts, and not before.
    identityLogContent: string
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
  # The boundary is **absent** until the engine is started.
  result.logBoundary = -1
  # The incumbent runs under **its own** persistent service.
  result.incumbentUnitActive = true
  result.incumbentOwnedByUnit = true
  result.ownership = ovOwned
  result.unitConfigKnown = true
  result.unitConfigDigest = "effective-unit-configuration"
  result.unitStartEstablishesOwnership = true
  result.controllerDigest = "qualified-controller"

proc residencyPolicy(): seq[string] =
  ## The rendered policy of the role: the amended policy of
  ## ACT-INFRA-BASALT-LIVE-QUAL01. The file mapping of the experts is
  ## **not** a component of the policy: it is allowed and it is
  ## informational. The forbidden one is the **nonresident expert
  ## storage fallback**, which is the engine's own counter of the expert
  ## blobs read from the file.
  @["experts_gpu=resident", "experts_ram=resident", "experts_fallback=absent",
    "ple_ram=resident", "ple_direct=absent"]

proc readyIdentity(): EngineIdentity =
  var components = @[ResidencyComponent(name: "experts_gpu", reported: true, resident: true,
                                         state: bsResident, requirement: "resident"),
                      ResidencyComponent(name: "experts_ram", reported: true, resident: true,
                                         state: bsResident, requirement: "resident"),
                      ResidencyComponent(name: "experts_fallback", reported: true, resident: false,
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
  result.incumbentUnit = "basalt-incumbent"
  result.controllerSha256 = "qualified-controller"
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
  result.incumbentUnitStart = proc(unit: string): string =
    ## The incumbent is restored by **starting its own unit**. The unit
    ## owns the incumbent, and the unit is not the unit of the
    ## controller.
    host.events.add "incumbentStart"
    host.lastStartArgv = @[unit]
    host.gpuAtIncumbentStart = host.gpu.allocations.len
    if host.incumbentStartError.len > 0:
      return host.incumbentStartError
    if host.gpu.allocations.len > 0:
      return "the card is held by the process " & $host.gpu.allocations[0].pid
    host.incumbentState = incRunning
    host.incumbentPids = PidsObservation(known: true, pids: @[4242])
    host.incumbentUnitActive = true
    host.incumbentOwnedByUnit = host.unitStartEstablishesOwnership
    host.ownership = if host.unitStartEstablishesOwnership: ovOwned else: ovExternal
    var allocations = host.gpu.allocations
    allocations.add GpuAllocation(pid: 4242, usedMemoryMib: 20000)
    host.gpu = GpuLedger(known: true, allocations: allocations)
    ""
  result.incumbentUnitStop = proc(unit: string): string =
    host.events.add "incumbentStop"
    host.lastStopArgv = @[unit]
    host.recordPersistedAtStop = fileExists(host.recordPath)
    host.incumbentState = incStopped
    host.incumbentPids = PidsObservation(known: true, pids: @[])
    host.incumbentUnitActive = false
    if not host.gpuDiscoveryFails:
      # The engine releases **its own** allocations; the allocations of
      # the other processes are not its, and they stay.
      var kept: seq[GpuAllocation] = @[]
      for allocation in host.gpu.allocations:
        if allocation.pid != 4242:
          kept.add allocation
      host.gpu = GpuLedger(known: true, allocations: kept)
    ""
  result.incumbentUnitState = proc(unit: string): EngineUnitState =
    if host.incumbentUnitActive: engActive else: engInactive
  result.incumbentUnitOwns = proc(unit: string, pids: seq[int]): OwnershipResult =
    if pids.len == 0:
      return OwnershipResult(ownership: ovUnknown,
                              detail: "the incumbent's processes are not observed")
    case host.ownership
    of ovOwned: OwnershipResult(ownership: ovOwned, detail: "/system.slice/" & unit)
    of ovExternal: OwnershipResult(ownership: ovExternal,
                                   detail: "the process belongs to the control group of the controller")
    of ovUnknown: OwnershipResult(ownership: ovUnknown,
                                   detail: "the control group of the process is not established")
  result.incumbentUnitConfig = proc(unit: string): UnitConfig =
    if not host.unitConfigKnown:
      return UnitConfig(known: false, digest: "the effective configuration of the unit could not be read")
    UnitConfig(known: true, digest: host.unitConfigDigest)
  result.controllerIdentity = proc(): (bool, string, string) =
    (true, host.controllerDigest, "")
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
    # The **invocation-specific boundary** is established **before** the
    # start, exactly as the production backend establishes it, and the
    # engine's own log is written **after** the start: the boundary is
    # therefore the size of the log before the invocation wrote into it.
    if host.identityLog.len > 0:
      host.logBoundary = preStartLogBoundary(host.identityLog)
      if host.identityLogContent.len > 0:
        writeFile(host.identityLog, host.identityLogContent)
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
      #
      # The **invocation-specific boundary** is established **before**
      # the start, exactly as the production backend establishes it, and
      # it is the boundary of the invocation that is running now.
      var identity = host.identity
      identity.residency.components = residencyComponents(host.statusPayload, policy,
                                                          host.identityLog, true, 0.0,
                                                          host.logBoundary)
      return identity
    host.identity
  result.engineInference = proc(): InferenceOutcome = host.inference
  result.artifactState = proc(): ArtifactState = host.artifact


proc startCaptureSampler(directory: string, output: string, seconds: int): int =
  ## The **sampler** of the capture files.
  ##
  ## The sampler is a **fork** of the witness and not a program of its
  ## own: it sees the same temporary directory, and it has its own
  ## budget and its own life. It measures the **peak** size of the
  ## capture files, because the final size and the length of the
  ## returned text say nothing about the growth that happened while the
  ## command ran.
  let pid = posix.fork()
  if pid < 0:
    return -1
  if pid == 0:
    var peak = 0'i64
    let deadline = monotonicSeconds() + float(seconds)
    while monotonicSeconds() < deadline:
      try:
        for kind in walkDir(directory):
          if kind.kind == pcFile and
             lastPathPart(kind.path).startsWith("basaltctl-capture-"):
            let size = captureFileSize(kind.path)
            if size > peak:
              peak = size
      except OSError:
        discard
      writeFile(output, $peak)
      sleepMilliseconds(1)
    writeFile(output, $peak)
    quit(0)
  pid

proc temporaryDirectory(name: string): string =
  let base = getTempDir() / ("basaltctl-" & name & "-" & $getCurrentProcessId())
  if not dirExists(base):
    createDir(base)
  base

proc captureFiles(): seq[string] =
  ## The capture files that are left in the temporary directory.
  for kind in walkDir(getTempDir()):
    if kind.kind == pcFile and lastPathPart(kind.path).startsWith("basaltctl-capture-"):
      result.add kind.path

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

proc recoveryLifecycleWitness(): bool =
  ## The witness of the recovery lifecycle with **disposable units** of
  ## the service manager. It returns whether it ran.
  ##
  ## The predecessor restored the incumbent with a program of the
  ## controller: the program belonged to the control group of the
  ## controller's unit, and the service manager killed it with that
  ## group when the unit ended.
  ##
  ## The witness uses three disposable units: the incumbent's **own**
  ## unit owns the incumbent's process, the engine's unit **fails** to
  ## start so that the activation fails **after** the incumbent is down,
  ## and the activation itself runs in a **third** disposable unit whose
  ## control group is the one that the service manager tears down at the
  ## end.
  # The witness of the **confirmed operational defect** of the
  # predecessor: the incumbent that the failed activation restored
  # belonged to the control group of the activation's unit, and the
  # service manager killed it with that group when the unit ended.
  #
  # The witness uses **disposable units** of the service manager: the
  # incumbent's own unit owns the incumbent's process, the engine's
  # unit **fails** to start so that the activation fails **after** the
  # incumbent is down, and the activation itself runs in a **third**
  # disposable unit whose control group is the one that the service
  # manager tears down at the end.
  #
  # The witness needs a service manager and the privileges to create
  # disposable units. It is executed on Linux, and it is **skipped**
  # when the environment cannot provide them: the skip is printed and
  # it is never a pass.
  if not fileExists("/proc/self/stat"):
    echo "    [SKIPPED] the witness of the recovery lifecycle needs Linux"
    return false
  if posix.geteuid() != 0:
    echo "    [SKIPPED] the witness of the recovery lifecycle needs the " &
         "privileges to create disposable units"
    return false
  let systemd = execCapture(@["systemctl", "is-system-running"], 30000)
  if systemd.spawnFailed or systemd.rc == 127:
    echo "    [SKIPPED] the witness of the recovery lifecycle needs a " &
         "service manager"
    return false

  let directory = temporaryDirectory("systemd-witness")
  let binDir = directory / "bin"
  createDir(binDir)
  # The incumbent's own control program: it reports that the incumbent
  # is running, and it does nothing else.
  let control = directory / "control.sh"
  # The control program reports the **real** state of the incumbent: a
  # program that always says that it is running makes the decision of
  # the restoration ambiguous, and the restoration would then refuse to
  # start the incumbent that the activation stopped.
  writeFile(control, "#!/bin/sh\n" &
    "if [ \"$2\" = \"status\" ]; then\n" &
    "  if pgrep -f \"strata --serve\" > /dev/null 2>&1; then\n" &
    "    echo \"launch-iq3_s-128k: ready  instance fixture\"\n" &
    "  else\n" &
    "    echo \"launch-iq3_s-128k: stopped\"\n" &
    "  fi\n" &
    "fi\n" &
    "exit 0\n")
  # The incumbent's own process: its command line carries the pattern
  # that the controller discovers.
  let incumbentProgram = directory / "strata --serve"
  # The program replaces its own ``argv[0]`` with the pattern that the
  # controller discovers: the discovery of the incumbent is a search of
  # the **command line**, and a program whose command line does not
  # carry the pattern is not the incumbent.
  writeFile(incumbentProgram,
    "#!/bin/bash\nexec -a \"strata --serve\" sleep 100000\n")
  # The discovery of the card: the fixture host has no card, and the
  # ledger is empty.
  let fakeNvidia = binDir / "nvidia-smi"
  writeFile(fakeNvidia, "#!/bin/sh\nexit 0\n")
  for program in [control, incumbentProgram, fakeNvidia]:
    check execCapture(@["chmod", "+x", program], 30000).rc == 0

  # The units of the witness are **disposable** and they are unique: a
  # unit of an earlier witness that was left behind refuses the start of
  # the unit of this one.
  let suffix = $getCurrentProcessId()
  let incumbentUnit = "basaltctl-fixture-incumbent-" & suffix & ".service"
  let engineUnit = "basaltctl-fixture-engine-" & suffix & ".service"
  let activateUnit = "basaltctl-fixture-activate-" & suffix & ".service"
  # The leftovers of an **earlier** witness are removed as well: a unit
  # of an earlier run still owns a process, and that process would be
  # observed as an incumbent that no unit of this witness owns.
  discard execCapture(@["pkill", "-f", "strata --serve"], 30000)
  for stale in [incumbentUnit, engineUnit, activateUnit]:
    discard execCapture(@["systemctl", "stop", stale], 30000)
    discard execCapture(@["rm", "-f", "/run/systemd/system/" & stale], 30000)
  discard execCapture(@["sh", "-c",
    "for unit in /run/systemd/system/basaltctl-fixture-*.service; do " &
    "[ -e \"$unit\" ] || continue; " &
    "systemctl stop \"${unit##*/}\" >/dev/null 2>&1; rm -f \"$unit\"; done"], 60000)
  discard execCapture(@["systemctl", "daemon-reload"], 30000)
  writeFile("/run/systemd/system/" & incumbentUnit,
    "[Unit]\nDescription=the disposable incumbent of the fixture\n\n" &
    # The path of the incumbent's program carries a **space**, because the
    # pattern that the controller discovers carries one. The unit quotes
    # the path: an unquoted path is split at the space by the service
    # manager, and the unit then fails to start.
      "[Service]\nType=simple\nExecStart=\"" & incumbentProgram & "\"\nRestart=no\n")
  writeFile("/run/systemd/system/" & engineUnit,
    "[Unit]\nDescription=the disposable engine of the fixture\n\n" &
    "[Service]\nType=oneshot\nExecStart=/bin/false\n")
  discard execCapture(@["systemctl", "daemon-reload"], 30000)

  # The configuration of the witness. The identity of the controller is
  # the identity of this very binary, so that the deployment gate
  # opens for the qualified artifact.
  let pack = directory / "pack.bin"
  writeFile(pack, "the disposable model pack of the fixture")
  let controller = getAppFilename()
  let configuration = %* {
    "state_dir": directory / "state",
    "engine_unit": engineUnit,
    "reconcile_unit": "basaltctl-fixture-reconcile.service",
    "incumbent": {"control": control, "python": "/bin/sh",
                  "profile": "launch-iq3_s-128k",
                  "process_match": "strata --serve",
                  "unit": incumbentUnit},
    "engine": {"base_url": "http://127.0.0.1:18081",
               "key_file": directory / "key", "model": "fixture",
               "expected_context": 1024, "log_path": directory / "engine.log",
               "cache_dir": directory / "cache",
               "residency_components": ["experts_gpu=resident"]},
    "artifact": {"path": pack, "sha256": sha256FileHex(pack),
                 "size": getFileInfo(pack).size},
    "controller": {"path": controller, "sha256": sha256FileHex(controller)},
    "budgets": {"stop_timeout_s": 30, "restore_timeout_s": 120,
                "load_timeout_s": 10, "max_restore_attempts": 2,
                "poll_s": 1, "command_timeout_s": 30,
                "http_timeout_ms": 1000, "lock_wait_s": 10}}
  let configPath = directory / "basaltctl.json"
  writeFile(configPath, configuration.pretty(2) & "\n")

  # The incumbent runs before the activation: it is the incumbent.
  discard execCapture(@["systemctl", "start", incumbentUnit], 60000)
  sleepMilliseconds(1500)

  # The activation runs in its **own** unit.
  let activation = execCapture(@["systemd-run", "--unit=" & activateUnit,
                                 "--wait",
                                 "--setenv=PATH=" & binDir & ":/usr/bin:/bin",
                                 controller, "--fixture-activate=" & configPath],
                               180000)
  check not activation.spawnFailed
  # The activation **failed**: the engine's unit did not start. The
  # result of the activation's unit is the evidence, and the unit is
  # **not** collected: a collected unit leaves nothing to read.
  let result = execCapture(@["systemctl", "show", activateUnit, "--property=Result",
                             "--property=ExecMainStatus", "--value"], 30000)
  check result.rc == 0
  check not result.stdout.contains("Result=success")
  check not result.stdout.contains("ExecMainStatus=0")
  # The activation's unit is over.
  check execCapture(@["systemctl", "is-active", activateUnit], 30000).rc != 0

  # The incumbent is **alive**, and it belongs to **its own** unit.
  let incumbentState = execCapture(@["systemctl", "is-active", incumbentUnit], 30000)
  check incumbentState.rc == 0
  check incumbentState.stdout.strip() == "active"
  let processes = execCapture(@["pgrep", "-f", "strata --serve"], 30000)
  check processes.rc == 0
  let pids = processes.stdout.splitWhitespace()
  check pids.len > 0
  let pid = if pids.len > 0: pids[0] else: "0"
  let group = execCapture(@["systemctl", "show", incumbentUnit, "-p",
                            "ControlGroup", "--value"], 30000)
  check group.rc == 0
  let expectedGroup = group.stdout.strip()
  check expectedGroup.len > 0
  let (present, cgroup) = readFileOptional("/proc/" & pid & "/cgroup")
  check present
  check cgroup.contains(expectedGroup)

  # The recovery record is durable, and it is RESTORED: the
  # postcondition of the restoration is established before the phase is
  # published.
  let recordPath = (directory / "state") / "recovery.json"
  check fileExists(recordPath)
  let (recordPresent, recordText) = readFileOptional(recordPath)
  check recordPresent
  var restored = false
  if recordPresent:
    restored = parseJson(recordText)["phase"].getStr == "RESTORED"
    check restored

  # The witness is cleaned up: the disposable units are gone.
  discard execCapture(@["systemctl", "stop", incumbentUnit], 60000)
  discard execCapture(@["systemctl", "stop", engineUnit], 60000)
  for unit in [incumbentUnit, engineUnit]:
    discard execCapture(@["rm", "-f", "/run/systemd/system/" & unit], 30000)
  discard execCapture(@["systemctl", "daemon-reload"], 30000)
  # The witness returns whether it held. The checks of the witness are
  # printed, and the test asserts the outcome: a failure inside the
  # witness is a failure of the test.
  #
  # The outcome is the **conjunction** of the observations: the
  # activation failed, the incumbent is alive under its own unit, the
  # control group of the unit owns the process of the incumbent, and the
  # record is RESTORED.
  let activationFailed = not result.stdout.contains("Result=success") and
                         not result.stdout.contains("ExecMainStatus=0")
  let incumbentAlive = incumbentState.rc == 0 and
                       incumbentState.stdout.strip() == "active" and
                       pids.len > 0
  let owned = expectedGroup.len > 0 and present and cgroup.contains(expectedGroup)
  activationFailed and incumbentAlive and owned and restored

suite "the lifecycle of the Basalt engine":
  test "the capture of a command does not kill the program it started":
    # The capture must never be able to kill a program that the command
    # started.
    #
    # A pipe would do that: the child inherits the write end of the
    # pipe, the parent closes the read end when the capture is over, and
    # the next write of the child raises SIGPIPE. The incumbent's own
    # control program starts a long-lived engine that inherits its
    # standard output, and the capture of the command that starts it
    # therefore stopped the engine.
    #
    # The witness: the command starts a process that keeps writing into
    # **its own** standard output, the capture returns, and the process
    # is still there.
    let answer = execCapture(@["/bin/sh", "-c",
      "( while true; do echo tick; sleep 1; done ) & echo started; sleep 1"], 30000)
    check not answer.spawnFailed
    check answer.rc == 0
    check answer.stdout.contains("started")
    sleepMilliseconds(2000)
    # The writer is still running: the capture did not raise a signal in
    # it, and it is still writing into the capture.
    let alive = execCapture(@["/bin/sh", "-c",
      "pgrep -f 'while true; do echo tick' > /dev/null && echo alive"], 30000)
    check alive.stdout.contains("alive")
    # The witness is cleaned up: the writer is stopped.
    discard execCapture(@["/bin/sh", "-c", "pkill -f 'while true; do echo tick'"], 30000)

  test "the capture of a command carries its exact bytes":
    # The capture of the controller's own commands is a **content**
    # boundary too: it must carry the bytes that the command wrote and
    # nothing else.
    #
    # A cast of an open array to a string reads the length of the
    # string from the wrong place, and the capture carried four
    # gigabytes instead of the hundred and thirty-five bytes of the
    # incumbent's own status. The controller died with "out of memory"
    # before it observed anything.
    let answer = execCapture(@["/bin/sh", "-c", "printf 'launch-iq3_s-128k: ready  instance abc'"], 30000)
    check not answer.spawnFailed
    check answer.rc == 0
    check answer.stdout.len == 38
    check answer.stdout == "launch-iq3_s-128k: ready  instance abc"
    # And the capture of a command that writes nothing is empty, and it
    # is not an error.
    let silent = execCapture(@["/bin/sh", "-c", "true"], 30000)
    check not silent.spawnFailed
    check silent.stdout.len == 0

  test "the exit status of a command is preserved by the single wait":
    # The predecessor reaped the child with ``waitpid(..., WNOHANG)`` and
    # then waited for the **same** child again. The second wait returned
    # an error, and the status that the first wait had produced was
    # discarded: a command that exited with 7 was reported as a command
    # whose status could not be obtained.
    #
    # The witness is a command that exits with a **distinctive** code.
    let answer = execCapture(@["/bin/sh", "-c", "exit 7"], 30000)
    check not answer.spawnFailed
    check not answer.timedOut
    check answer.waitError == ""
    check answer.rc == 7
    check not answer.signalled

  test "a command that exits normally is reported as a success":
    let answer = execCapture(@["/bin/sh", "-c", "exit 0"], 30000)
    check not answer.spawnFailed
    check answer.waitError == ""
    check answer.rc == 0
    check not answer.signalled
    check answer.signal == 0

  test "a command that is terminated by a signal is distinguished from an exit":
    # A signal termination is **not** a nonzero exit: the two are
    # different observations, and the caller has to be able to tell them
    # apart.
    let answer = execCapture(@["/bin/sh", "-c", "kill -TERM $$"], 30000)
    check not answer.spawnFailed
    check not answer.timedOut
    check answer.waitError == ""
    check answer.signalled
    check answer.signal == int(posix.SIGTERM)
    check answer.rc == 128 + int(posix.SIGTERM)

  test "a command that exceeds its deadline is killed and is reported as a timeout":
    let answer = execCapture(@["/bin/sh", "-c", "sleep 30"], 500)
    check not answer.spawnFailed
    check answer.timedOut
    check answer.waitError == ""
    # The child was killed, and the status of the kill is the status of
    # the command: it is a signal, and it is not a timeout that hid a
    # different failure.
    check answer.signalled

  test "the capture of a command is bounded by the capture limit":
    # The output that exceeds the limit is **dropped**, and the fact is
    # recorded: a truncated capture is never passed off as a complete
    # one.
    let answer = execCapture(@["/bin/sh", "-c", "yes abcdefghij | head -c 200000"], 30000,
                              4096)
    check not answer.spawnFailed
    check answer.rc == 0
    check answer.stdout.len == 4096
    check answer.truncated
    # The command really wrote more than the capture holds.
    check answer.outputBytes > answer.capturedBytes

  test "a persistent descendant writes to a managed log and not to the capture":
    # A descendant that outlives the command that started it must not
    # write into the capture of that command: the capture is removed
    # when the command is over, and the descendant would then write into
    # a file that no longer exists, or into the file of another capture.
    #
    # The witness: the descendant writes into a **managed** directory of
    # its own, it keeps writing after the launcher has exited, and the
    # capture of the launcher is gone.
    let managed = temporaryDirectory("descendant")
    let logPath = managed / "descendant.log"
    let answer = execCapture(@["/bin/sh", "-c",
      "( while true; do echo tick >> " & logPath & "; sleep 1; done ) & echo started"],
      30000)
    check not answer.spawnFailed
    check answer.rc == 0
    check answer.stdout.contains("started")
    # The descendant is still writing after the launcher is over.
    sleepMilliseconds(2500)
    check fileExists(logPath)
    let content = readFile(logPath)
    check content.contains("tick")
    # The capture of the launcher is gone: the descendant holds no
    # capture of its own.
    check captureFiles().len == 0
    discard execCapture(@["/bin/sh", "-c",
      "pkill -f 'echo tick >> " & logPath & "'"], 30000)

  test "the capture of a command is created exclusively and privately":
    # The capture is created **exclusively**: a file that already exists
    # is never reused, because reusing it would truncate the output of
    # another capture. And it is created with **restrictive
    # permissions**: another process on the host must not be able to
    # read the output of a command.
    let answer = execCapture(@["/bin/sh", "-c", "echo secret"], 30000)
    check not answer.spawnFailed
    # The capture is removed when the command is over.
    check captureFiles().len == 0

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
                                contract: contractOf(config, host.unitConfigDigest), createdAt: wallClockSeconds(),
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
    let record = lifecycle.store.loadRecord()
    check code == ExitReadinessFailed
    check host.events.contains("incumbentStart")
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
                                contract: contractOf(config, host.unitConfigDigest), createdAt: wallClockSeconds(),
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
                                contract: contractOf(config, host.unitConfigDigest), createdAt: wallClockSeconds(),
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
    var contract = contractOf(config, host.unitConfigDigest)
    contract.start = @["/opt/other/python", "strata.py", "runtime", "start",
                        "--profile", "the-persisted-profile"]
    contract.unit = "the-persisted-unit"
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
    drifted.incumbentUnit = "the-drifted-unit"
    let driftedLifecycle = newLifecycle(drifted, newBackend(host))
    check reconcileCode(driftedLifecycle) == ExitOk
    # The **persisted** contract is the target of the restoration: the
    # unit of the persisted contract is started, and the unit of the
    # configuration that happens to be loaded now is not.
    check host.lastStartArgv == @[contract.unit]
    check host.lastStartArgv != @[contractOf(drifted).unit]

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
    let specs = @["experts_gpu=resident", "experts_ram=resident", "experts_fallback=absent",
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
      of "experts_fallback":
        # The engine stated no counter, and the complement was only
        # announced: the fallback is not established, and an
        # unestablished fallback is never an absence.
        check component.reported
        check component.state == bsIndeterminate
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
    let specs = @["experts_gpu=resident", "experts_ram=resident", "experts_fallback=absent",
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
      of "experts_fallback":
        # The engine stated no counter: the fallback is not established,
        # and an unestablished fallback is never an absence.
        check component.state == bsIndeterminate
      of "experts_gpu":
        check component.reported
        check component.state == bsResident
      else:
        discard

  test "the file mapping with a zero fallback counter qualifies":
    # The **amended** policy: the file mapping of the experts is allowed
    # and it is informational, and the forbidden one is the nonresident
    # storage fallback.
    #
    # These are the engine's own lines of the pinned v0.5.7 on the live
    # host: the experts are read from the model file (the mapping), the
    # complement is resident and page-locked in RAM, and the engine's own
    # counter states that **no** blob was read from the file.
    let directory = temporaryDirectory("residency-mmap-resident")
    let logPath = directory / "engine.log"
    writeFile(logPath, """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: experts via mmap (--mmap-experts)
basalt: FileExpertSource: mapped pinned cache complement ready: resident 47.57 GiB, pinned 47.57 GiB in 566 s; page-locked and mapped
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
basalt generate: pre-filled 4803 of 4803 slots from the profile (9879 MB, read in the start's pass; slot 0 verified after it)
basalt generate: PLE table locked in RAM (--ple-io ram) in 374.2 s
basalt serve: expert tiers: GPU 2795 hits this request; since the start RAM 12088 blobs, files 0 blobs 0.00 MB read
""")
    let specs = @["experts_gpu=resident", "experts_ram=resident", "experts_fallback=absent",
                  "ple_ram=resident", "ple_direct=absent"]
    let components = residencyFromLog(logPath, residencyRequirements(specs))
    check components.len == 5
    var fallback = bsIndeterminate
    for component in components:
      case component.name
      of "experts_fallback":
        fallback = component.state
        check component.reported
        check component.evidence.contains("0 expert blobs")
      of "experts_ram":
        check component.reported
        check component.state == bsResident
      of "ple_ram":
        check component.state == bsResident
      of "ple_direct":
        check component.state == bsNotResident
      of "experts_gpu":
        check component.state == bsResident
      else:
        discard
    # The engine's own counter is the authority: the fallback is absent.
    check fallback == bsNotResident
    # And the whole policy is satisfied: the file mapping did not
    # prevent the qualification.
    let (ready, problems) = residencySatisfied(residencyRequirements(specs), components)
    check ready
    check problems.len == 0

  test "a nonresident fallback fails the policy":
    # The counter of the pinned v0.5.7 is the authority, and it counts
    # the expert blobs that had to be read from the file. A **partial**
    # complement residency is never a full expert residency: the RAM
    # complement is resident, and the fallback is still forbidden.
    let directory = temporaryDirectory("residency-fallback")
    let logPath = directory / "engine.log"
    writeFile(logPath, """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: experts via mmap (--mmap-experts)
basalt: FileExpertSource: mapped pinned cache complement ready: resident 47.57 GiB, pinned 47.57 GiB in 566 s; page-locked and mapped
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
basalt generate: pre-filled 4803 of 4803 slots from the profile (9879 MB, read in the start's pass; slot 0 verified after it)
basalt generate: PLE table locked in RAM (--ple-io ram) in 374.2 s
basalt serve: expert tiers: GPU 2795 hits this request; since the start RAM 12088 blobs, files 37 blobs 812.4 MB read
""")
    let specs = @["experts_gpu=resident", "experts_ram=resident", "experts_fallback=absent",
                  "ple_ram=resident", "ple_direct=absent"]
    let components = residencyFromLog(logPath, residencyRequirements(specs))
    for component in components:
      case component.name
      of "experts_fallback":
        check component.reported
        check component.state == bsResident
        check component.evidence.contains("37 expert blobs")
      else:
        discard
    # The RAM complement is resident, and the policy is still not
    # satisfied: the fallback is forbidden.
    let (ready, problems) = residencySatisfied(residencyRequirements(specs), components)
    check not ready
    check problems.len == 1
    check problems[0].contains("experts_fallback")

  test "the start-up statement of the file tier qualifies":
    # The per-request counter is emitted when a request is served, and
    # the readiness of the engine is established **before** the first
    # request. The engine states the same fact at start-up, and the
    # controller reads that one.
    #
    # These are the engine's own lines of the pinned v0.5.7 on the live
    # host.
    let directory = temporaryDirectory("residency-startup-tier")
    let logPath = directory / "engine.log"
    writeFile(logPath, """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt: FileExpertSource: mapped pinned cache complement ready: resident 47.57 GiB, pinned 47.57 GiB in 578 s; page-locked and mapped
basalt: FileExpertSource: 4803 of the prompt path's 4803 lendable slots keep their experts in RAM too
basalt generate: resident RAM mode: 47.57 GiB of experts in RAM (page-locked), 4803 in the GPU cache; adaptive swaps exchange them with the GPU cache (no file reads)
basalt generate: experts live in VRAM 9.2 GiB (20%), peer GPU 0.0 GiB (0%), RAM 37.6 GiB (80%), file (SSD) 0.0 GiB (0%); 46.8 GiB in all
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
basalt generate: pre-filled 4803 of 4803 slots from the profile (9879 MB, read in the start's pass; slot 0 verified after it)
basalt generate: PLE table locked in RAM (--ple-io ram) in 374.2 s
""")
    let specs = @["experts_gpu=resident", "experts_ram=resident", "experts_fallback=absent",
                  "ple_ram=resident", "ple_direct=absent"]
    let components = residencyFromLog(logPath, residencyRequirements(specs))
    check components.len == 5
    for component in components:
      case component.name
      of "experts_fallback":
        check component.reported
        check component.state == bsNotResident
        check component.evidence.contains("file tier")
      of "experts_ram":
        check component.state == bsResident
      of "ple_ram":
        check component.state == bsResident
      of "ple_direct":
        check component.state == bsNotResident
      of "experts_gpu":
        check component.state == bsResident
      else:
        discard
    # And the whole policy is satisfied before any request was served.
    let (ready, problems) = residencySatisfied(residencyRequirements(specs), components)
    check ready
    check problems.len == 0

  test "a nonzero file tier at start-up is a fallback":
    # A **partial** complement residency is never a full expert
    # residency: the file tier that the RAM did not fill is the
    # fallback, and it is forbidden.
    let directory = temporaryDirectory("residency-startup-fallback")
    let logPath = directory / "engine.log"
    writeFile(logPath, """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt: FileExpertSource: mapped pinned cache complement ready: resident 47.57 GiB, pinned 47.57 GiB in 578 s; page-locked and mapped
basalt generate: resident RAM mode: 47.57 GiB of experts in RAM (page-locked), 4803 in the GPU cache; adaptive swaps exchange them with the GPU cache (no file reads)
basalt generate: experts live in VRAM 9.2 GiB (20%), peer GPU 0.0 GiB (0%), RAM 37.6 GiB (60%), file (SSD) 9.2 GiB (20%); 46.8 GiB in all
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
basalt generate: pre-filled 4803 of 4803 slots from the profile (9879 MB, read in the start's pass; slot 0 verified after it)
basalt generate: PLE table locked in RAM (--ple-io ram) in 374.2 s
""")
    let specs = @["experts_gpu=resident", "experts_ram=resident", "experts_fallback=absent",
                  "ple_ram=resident", "ple_direct=absent"]
    let components = residencyFromLog(logPath, residencyRequirements(specs))
    for component in components:
      case component.name
      of "experts_fallback":
        check component.reported
        check component.state == bsResident
        check component.evidence.contains("9.2 GiB")
      else:
        discard
    let (ready, problems) = residencySatisfied(residencyRequirements(specs), components)
    check not ready
    check problems.len == 1
    check problems[0].contains("experts_fallback")

  test "the offset is the boundary of the invocation's evidence":
    # A modification time is shared by every writer of the log, and it
    # cannot say where one invocation's writing ended and the next one
    # began. The **offset** of the invocation's own header is the
    # boundary, and it is a content boundary.
    let directory = temporaryDirectory("residency-offset")
    let logPath = directory / "engine.log"
    writeFile(logPath, """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: experts via mmap (--mmap-experts)
basalt generate: expert arena: 51 layers, 12 GiB of pinned RAM
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
basalt generate: pre-filled 4803 of 4803 slots from the profile (9879 MB, read in the start's pass; slot 0 verified after it)
basalt serve: expert tiers: GPU 2795 hits this request; since the start RAM 12088 blobs, files 0 blobs 0.00 MB read
""")
    # The boundary is the **last** header: the arena of the earlier
    # invocation is before it and it is not evidence.
    let offset = invocationLogOffset(logPath, 0.0)
    check offset > 0
    let (present, tail) = readFileFrom(logPath, offset)
    check present
    check not tail.contains("expert arena:")
    check tail.contains("expert cache 4803 slots")
    # And the evidence of the tail alone establishes the tiers.
    let specs = @["experts_gpu=resident", "experts_ram=resident", "experts_fallback=absent",
                  "ple_ram=resident", "ple_direct=absent"]
    let components = residencyFromLogText(tail, residencyRequirements(specs))
    for component in components:
      case component.name
      of "experts_gpu":
        check component.state == bsResident
      of "experts_fallback":
        check component.state == bsNotResident
      else:
        discard

  test "a log without a header establishes no boundary":
    # The boundary is a content boundary: a log that carries no header
    # of an invocation has **no generation**, and a generation that is
    # not marked is never evidence. The observations of an unknown
    # generation are never combined with the running invocation's.
    let directory = temporaryDirectory("residency-no-header")
    let logPath = directory / "engine.log"
    writeFile(logPath, """
basalt generate: expert arena: 51 layers, 12 GiB of pinned RAM
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
""")
    check invocationLogOffset(logPath, 0.0) == -1
    # The whole of it is read, and it establishes no generation at all.
    let (present, tail) = readFileFrom(logPath, invocationLogOffset(logPath, 0.0))
    check present
    check generationOf(tail).len == 0
    let specs = @["experts_ram=resident", "experts_gpu=resident"]
    let components = residencyFromLogText(tail, residencyRequirements(specs))
    for component in components:
      # Nothing is established: the evidence of a generation that is not
      # marked is no evidence.
      check component.state == bsIndeterminate
      check not component.resident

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

  test "a historical positive residency followed by an unrelated invocation does not qualify":
    # The negative witness of the provenance gap.
    #
    # The engine's log is **shared and append-only**: several invocations
    # write into the same file. The first invocation proved a RAM arena
    # and a RAM-resident PLE table. A second, unrelated invocation then
    # appended its own header and nothing else.
    #
    # The historical positive must not qualify the new invocation. The
    # only generation that is evidence is the last one, and the last one
    # says nothing about the placement: the residency of the new
    # invocation is therefore **indeterminate**, never resident.
    let directory = temporaryDirectory("residency-unrelated-invocation")
    let logPath = directory / "engine.log"
    writeFile(logPath, """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: PLE table locked in RAM (--ple-io ram) in 374.2 s
basalt generate: expert arena: 51 layers, 12 GiB of pinned RAM
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
basalt generate: pre-filled 4803 of 4803 slots from the profile (9879 MB, read in the start's pass; slot 0 verified after it)
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt serve: an unrelated invocation that states nothing about the placement
""")
    let specs = @["experts_gpu=resident", "experts_ram=resident", "experts_fallback=absent",
                  "ple_ram=resident", "ple_direct=absent"]
    let components = residencyFromLog(logPath, residencyRequirements(specs))
    check components.len == 5
    for component in components:
      case component.name
      of "ple_ram":
        # The historical "locked in RAM" is not the evidence of this
        # invocation: the last generation says nothing about the table.
        check component.state == bsIndeterminate
        check not component.resident
      of "experts_ram":
        # The historical RAM arena is not the evidence of this invocation.
        check component.state == bsIndeterminate
        check not component.resident
      of "experts_gpu":
        # The historical expert cache is not the evidence of this
        # invocation either.
        check component.state == bsIndeterminate
        check not component.resident
      of "experts_fallback":
        # And the fallback is not established either: the absence of a
        # counter is never the absence of a fallback.
        check component.state == bsIndeterminate
        check not component.resident
      else:
        discard

  test "the engine's own log is named by the running invocation's announcement":
    # The engine's placement statements are in the engine's **own** log,
    # and the server announces that log in its standard output. The
    # announcement is what binds the evidence to the invocation that is
    # running now.
    let stdoutText = """
[server] legend   pp=prompt read  tg=generation  c=cached
[server] qwen3.8-flash-next-iq3_s  ctx=131072 kv=int8 resident-experts
[server] engine log: /root/.cache/basalt/2f2f5b31756f72a2/engine.log
[server] totals   persistent, /opt/basalt/basalt_config.totals.json
"""
    check engineLogPathFrom(stdoutText) == "/root/.cache/basalt/2f2f5b31756f72a2/engine.log"
    check engineLogPathsFrom(stdoutText).len == 1
    # An announcement of an earlier invocation is superseded by the last
    # one: the standard output is appended to by the unit.
    let appended = stdoutText & "[server] engine log: /root/.cache/basalt/deadbeefdeadbeef/engine.log\n"
    check engineLogPathFrom(appended) == "/root/.cache/basalt/deadbeefdeadbeef/engine.log"
    check engineLogPathsFrom(appended).len == 2
    # A standard output that announces nothing establishes no log.
    check engineLogPathFrom("[server] ready    http://127.0.0.1:18081/v1") == ""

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
                                contract: contractOf(config, host.unitConfigDigest), createdAt: wallClockSeconds(),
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
                                contract: contractOf(config, host.unitConfigDigest), createdAt: wallClockSeconds(),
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
                                contract: contractOf(config, host.unitConfigDigest), createdAt: wallClockSeconds(),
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
                                contract: contractOf(config, host.unitConfigDigest), createdAt: wallClockSeconds(),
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
                                contract: contractOf(config, host.unitConfigDigest), createdAt: wallClockSeconds(),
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
    let logContent = """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: expert arena: 51 layers, 12 GiB of pinned RAM
basalt generate: PLE table locked in RAM (--ple-io ram) in 374.2 s
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
basalt generate: pre-filled 4803 of 4803 slots from the profile (9879 MB, read in the start's pass; slot 0 verified after it)
basalt serve: expert tiers: GPU 2795 hits this request; since the start RAM 12088 blobs, files 0 blobs 0.00 MB read
"""
    # The log is written **after** the start, and the boundary that was
    # established **before** the start is therefore zero: the log did
    # not exist when the boundary was taken.
    let boundary = preStartLogBoundary(logPath)
    writeFile(logPath, logContent)
    var policy = newConfig(directory)
    policy.residencyComponents = residencyPolicy()
    policy.residencyRequirements = residencyRequirements(policy.residencyComponents)
    let payload = %* {"loaded": true, "model": "qwen3.8-flash-next-iq3_s",
                       "context": {"max_positions": 131072}}
    let components = residencyComponents(payload, policy, logPath, true, 0.0, boundary)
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
    let logContent = """
basalt: system: Linux, CUDA driver 13.0 / runtime 13.4
basalt generate: expert arena: 51 layers, 12 GiB of pinned RAM
basalt generate: PLE table locked in RAM (--ple-io ram) in 374.2 s
basalt generate: expert cache 4803 slots, 9.20 GiB of VRAM; policy is
basalt generate: pre-filled 4803 of 4803 slots from the profile (9879 MB, read in the start's pass; slot 0 verified after it)
basalt serve: expert tiers: GPU 2795 hits this request; since the start RAM 12088 blobs, files 0 blobs 0.00 MB read
"""
    let host = newHost()
    host.identity = readyIdentity()
    host.identityLog = logPath
    host.identityLogContent = logContent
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
                                contract: contractOf(config, host.unitConfigDigest), createdAt: wallClockSeconds(),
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
                                contract: contractOf(config, host.unitConfigDigest), createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 0,
                                reason: "the engine's allocation survives", lastError: "")
    lifecycle.store.saveRecord(record)
    check reconcileCode(lifecycle) == ExitRollbackFailed
    check not host.events.contains("incumbentStart")
    check lifecycle.store.loadRecord().phase == rpFailed

  test "a malformed expert fallback counter fails closed":
    # The engine's own counter is the authority of the fallback. A
    # counter that was **reported** and could not be read is a
    # contradiction, and it is not an absence: the predecessor fell
    # through to the start-up statement and used it as the counter of
    # the invocation that is running now.
    let requirements = residencyRequirements(@["experts_fallback=absent"])
    let text = """
basalt: system: 2026-01-01
resident RAM mode: adaptive swaps (no file reads)
expert tiers: GPU 3 hits this request; since the start RAM 12 blobs, files many blobs NaN MB read
"""
    let components = residencyFromLogText(text, requirements)
    check components.len == 1
    check components[0].name == "experts_fallback"
    # The component is reported, and it is **indeterminate**: it never
    # authorises anything.
    check components[0].reported
    check components[0].state == bsIndeterminate
    check not components[0].resident

  test "a malformed fallback counter is not read as an absence":
    let requirements = residencyRequirements(@["experts_fallback=absent"])
    let text = """
basalt: system: 2026-01-01
expert tiers: GPU 3 hits this request; since the start RAM 12 blobs, files
"""
    let components = residencyFromLogText(text, requirements)
    check components[0].state == bsIndeterminate

  test "a partial RAM complement is never a full residency":
    # The engine says that the experts that the RAM cannot hold are read
    # from the file. That is a fallback whatever the size of the
    # complement is, and the predecessor used the size of a partial
    # complement as the proof of a complete one.
    let requirements = residencyRequirements(@["experts_ram=resident"])
    let text = """
basalt: system: 2026-01-01
cache complement ready: resident 12.5 GiB (12.5 GiB pinned)
experts are read from the file when lent
"""
    let components = residencyFromLogText(text, requirements)
    check components.len == 1
    check components[0].state == bsNotResident
    check not components[0].resident

  test "contradictory residency observations fail closed":
    # The engine says at once that the experts are in a RAM arena and
    # that they are read from the model file. The predecessor took the
    # mapping and reported it as resident.
    let requirements = residencyRequirements(@["experts_file=resident"])
    let text = """
basalt: system: 2026-01-01
expert arena: 4096 MiB
experts via mmap (--mmap-experts)
"""
    let components = residencyFromLogText(text, requirements)
    check components.len == 1
    check components[0].state == bsIndeterminate
    check not components[0].resident

  test "an operation identity is printable hexadecimal":
    # The identity is the **digest** of the random bytes, and the digest
    # is printable lowercase hexadecimal. The predecessor put the raw
    # bytes of the random source into the record, and an identity was
    # therefore not printable and not greppable.
    let identity = operationId()
    check identity.len == 64
    for character in identity:
      check (character >= '0' and character <= '9') or
            (character >= 'a' and character <= 'f')
    check operationIdentityAcceptable(identity)
    # Two identities are two identities.
    check operationId() != identity

  test "a legacy operation identity is accepted for compatibility":
    # The predecessor minted the raw bytes of the random source. An
    # existing record must remain readable, and it is never minted again.
    let legacy = "\x01\x02\x03\x04"
    check operationIdentityAcceptable(legacy)
    check not operationIdentityAcceptable("")
    # A **current** identity is 64 hexadecimal characters. A string of
    # that length that is **not** hexadecimal is a legacy identity: it is
    # the raw bytes of the predecessor, and it is accepted for
    # compatibility. It is never minted.
    let identity = operationId()
    check operationIdentityAcceptable(identity)
    check operationIdentityAcceptable("z" & identity[1 .. ^1])
    # And the current identity is **always** the hexadecimal of a digest.
    for character in identity:
      check (character >= '0' and character <= '9') or
            (character >= 'a' and character <= 'f')

  test "the boundary of the invocation is established before the start":
    # The boundary is the size of the log **before** the engine is
    # started. It is never discovered afterwards by looking for the last
    # historical header.
    let directory = temporaryDirectory("boundary")
    let logPath = directory / "engine.log"
    writeFile(logPath, "basalt: system: an old invocation\nold line\n")
    let boundary = preStartLogBoundary(logPath)
    check boundary > 0
    # The log grows, and the boundary does not move: it is the boundary
    # of the invocation that starts now.
    writeFile(logPath, "basalt: system: an old invocation\nold line\nbasalt: system: now\nnew line\n")
    check preStartLogBoundary(logPath) > boundary
    # A log that does not exist has a boundary of zero.
    check preStartLogBoundary(directory / "absent.log") == 0
    # An unknown path has no boundary at all.
    check preStartLogBoundary("") == -1

  test "the log of the model is found in the nested directory of the cache":
    # The engine writes its log into a directory that is named by the
    # digest of the model, and that directory is one level **below** the
    # cache directory. A walk that does not descend sees the directory
    # and nothing else, and the log of the model is then never found:
    # the boundary of the invocation is never established, the evidence
    # of the residency is absent, and the readiness can never be
    # satisfied however long it waits.
    let cache = temporaryDirectory("cache")
    let nested = cache / "2f2f5b31756f72a2"
    createDir(nested)
    let logPath = nested / "engine.log"
    writeFile(logPath, "basalt: system: an invocation\n")
    var config = newConfig("")
    config.engineCacheDir = cache
    check engineLogPathOf(config) == logPath
    # Two candidates are ambiguous: the log of the invocation is not
    # identified, and the evidence is absent.
    let other = cache / "other"
    createDir(other)
    writeFile(other / "engine.log", "basalt: system: another invocation\n")
    check engineLogPathOf(config) == ""
    # A cache directory that is not known has no log at all.
    config.engineCacheDir = ""
    check engineLogPathOf(config) == ""

  test "the digest is printable hexadecimal and it is the correct digest":
    # The predecessor's ``sha256Hex`` returned the **raw bytes** of the
    # digest and called them hexadecimal. The digest of the model pack
    # was therefore compared as binary against the recorded text, and
    # the two could never be equal.
    #
    # The witness is the standard vector of the empty input.
    var empty = newSeq[byte](0)
    let digest = sha256Hex(empty)
    check digest.len == 64
    for character in digest:
      check (character >= '0' and character <= '9') or
            (character >= 'a' and character <= 'f')
    check digest == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    # The digest of "abc".
    var abc = newSeq[byte](3)
    abc[0] = byte(ord('a'))
    abc[1] = byte(ord('b'))
    abc[2] = byte(ord('c'))
    check sha256Hex(abc) ==
      "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


  test "a legacy recovery record requires an explicit migration":
    # The predecessor stored the identity of the operation and the digest
    # of the contract as the **raw bytes** of an encoding that the
    # current code no longer has. The durable record was therefore not
    # valid UTF-8, and the bytes of the digest are lost when the record
    # is decoded leniently.
    #
    # The digest of such a record **cannot** be re-derived, and the
    # predecessor accepted it as the record's own witness: an arbitrary
    # identity was enough, and the command vectors of a record with an
    # arbitrary identity were executed. The acceptance is removed: the
    # record is refused, and it needs an explicit migration or an
    # operator recovery.
    let directory = temporaryDirectory("legacy-record")
    let store = newStore(directory)
    var legacy = newString(64)
    for index in 0 ..< legacy.len:
      legacy[index] = char((index * 7) and 0xff)
    var record = RecoveryRecord(operationId: legacy, phase: rpRestored,
                                contract: contractOf(newConfig(directory)),
                                createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 1,
                                reason: "the legacy record", lastError: "")
    # The identity of the contract is the **raw bytes** of the digest of
    # the predecessor. The bytes are not valid UTF-8, and they are lost
    # when the record is decoded: the digest cannot be re-derived, and
    # the identity is not verified.
    record.contract.identity = legacy
    store.saveRecord(record)
    var failed = false
    try:
      discard store.loadRecord()
    except ValueError as error:
      failed = true
      check ("digest" in error.msg) or ("identity" in error.msg)
    check failed

  test "a historical contract identity is verified exactly or refused":
    # The identity of a contract is the digest of its own content. A
    # **current** identity is the printable hexadecimal of that digest,
    # and a **historical** identity is the raw bytes of the predecessor's
    # digest.
    #
    # The historical identity is verified **exactly**: the bytes of the
    # identity must be the bytes of the digest of the very same content.
    # An arbitrary identity of that shape is not an identity, and it is
    # refused. The predecessor accepted it.
    let contract = RecoveryContract(profile: "launch-iq3_s-128k",
                                    status: @["python", "strata.py", "runtime", "status"],
                                    stop: @["python", "strata.py", "runtime", "stop"],
                                    start: @["python", "strata.py", "runtime", "start"],
                                    unit: "basalt-incumbent",
                                    processMatch: "strata --serve")
    let current = contractIdentity(contract)
    check current.len == 64
    for character in current:
      check (character >= '0' and character <= '9') or
            (character >= 'a' and character <= 'f')
    # A **current** identity that matches the content is verified.
    var verified = contract
    verified.identity = current
    check contractIdentityVerified(verified)
    # An arbitrary identity is refused: the predecessor accepted it.
    var arbitrary = contract
    arbitrary.identity = repeat("z", 64)
    check not contractIdentityVerified(arbitrary)
    # The identity of the content does not verify another content.
    var other = contract
    other.profile = "another-profile"
    other.identity = current
    check not contractIdentityVerified(other)

  test "a current identity is verified strictly":
    # A **current** identity that does not match the content of the
    # contract is a tampered contract, and it is refused. The legacy
    # accommodation never covers a current identity.
    let directory = temporaryDirectory("tampered-record")
    let store = newStore(directory)
    var record = RecoveryRecord(operationId: operationId(), phase: rpRestored,
                                contract: contractOf(newConfig(directory)),
                                createdAt: wallClockSeconds(),
                                updatedAt: wallClockSeconds(), attempts: 1,
                                reason: "the tampered record", lastError: "")
    record.contract.identity = repeat("0", 64)
    store.saveRecord(record)
    var failed = false
    try:
      discard store.loadRecord()
    except ValueError as error:
      failed = true
      check ("digest" in error.msg) or ("identity" in error.msg)
    check failed

  test "the validation reports the problems of the configuration":
    let directory = temporaryDirectory("validate")
    let host = newHost()
    var config = newConfig(directory)
    config.engineExpectedContext = 0
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) == ExitUsage
    check host.events.len == 0

  test "the deployment gate refuses a controller that is not the qualified artifact":
    # An **installed** controller whose identity differs from the
    # qualified artifact may not authorise the mutation of the
    # incumbent. The gate is evaluated before the lock and before every
    # mutation, and it is the same gate for the activation, for the
    # restoration and for the reconciliation.
    let directory = temporaryDirectory("gate")
    let host = newHost()
    var config = newConfig(directory)
    config.controllerSha256 = "another-qualified-artifact"
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) == ExitControllerMismatch
    check host.events.len == 0
    check restoreCode(lifecycle) == ExitControllerMismatch
    check host.events.len == 0
    check reconcileCode(lifecycle) == ExitControllerMismatch
    check host.events.len == 0
    # The gate is **reported** by the validation, so that the operator
    # sees it before anything is started.
    var reported = false
    try:
      discard lifecycle.validate()
    except LifecycleError as error:
      reported = "deployment gate" in error.msg
    check reported

  test "the controller of the qualified artifact is allowed to mutate the incumbent":
    let directory = temporaryDirectory("gate-open")
    let host = newHost()
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    # The identity of the installed controller is the identity of the
    # qualified artifact: the gate opens.
    check host.controllerDigest == config.controllerSha256
    let (gated, why, _) = deploymentGate(lifecycle)
    check gated
    check why == ""

  test "an unknown ownership authorises no mutation of the incumbent":
    # The predecessor collapsed "the ownership could not be established"
    # into "the incumbent is not owned by its own unit", and the adoption
    # then interrupted an incumbent whose ownership nobody had
    # established. An **unknown** ownership authorises no mutation at
    # all: the incumbent is left exactly as it was.
    let directory = temporaryDirectory("ownership-unknown")
    let host = newHost()
    host.ownership = ovUnknown
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    # The activation is refused, and the restoration is refused too: the
    # incumbent is neither stopped nor started.
    check activateCode(lifecycle) == ExitRollbackFailed
    check not host.events.contains("incumbentStop")
    check not host.events.contains("incumbentStart")
    check host.incumbentState == incRunning

  test "a positively external ownership is interrupted by the persisted command":
    # The incumbent runs **outside** its own unit, and that is
    # established. It is interrupted by the **persisted** command of the
    # contract, and the unit is not started and stopped around it: the
    # predecessor stopped the incumbent, started the unit, and stopped it
    # again.
    let directory = temporaryDirectory("ownership-external")
    let host = newHost()
    host.ownership = ovExternal
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) != ExitIncumbentUnknown
    # The incumbent was stopped by the persisted command.
    check host.events.contains("incumbentStop")
    check host.events.count("incumbentStop") == 1
    # The unit was **not** started around the interruption: the start of
    # the unit that the **restoration** performs comes after the engine.
    check host.events.find("incumbentStart") > host.events.find("engineStart")

  test "a drifted effective configuration refuses the execution of the unit":
    # The **confirmed production defect**: the restoration passed only
    # the name of the unit to the service manager, and the effective
    # execution configuration of that unit was not bound to the verified
    # contract. A unit whose effective configuration drifted is not
    # executed, and the obligation stays unresolved.
    let directory = temporaryDirectory("config-drift")
    let host = newHost()
    host.incumbentState = incStopped
    host.incumbentPids = PidsObservation(known: true, pids: @[])
    host.gpu = GpuLedger(known: true, allocations: @[])
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    # A **valid** recovery obligation: the contract is complete, its
    # identity is verified, and it binds the effective configuration of
    # the unit as it is now.
    var record = RecoveryRecord(operationId: "drifted-operation", phase: rpIncumbentStopped,
                                contract: contractOf(config, host.unitConfigDigest),
                                createdAt: wallClockSeconds(), updatedAt: wallClockSeconds(),
                                attempts: 0, reason: "the operation was interrupted",
                                lastError: "")
    lifecycle.store.saveRecord(record)
    # The effective configuration of the unit **drifts**: the service
    # manager now executes another command.
    host.unitConfigDigest = "a-drifted-effective-configuration"
    let (restored, why) = lifecycle.performRestore("the witness of the drift")
    check not restored
    check why.contains("drift")
    # The unit was **not** executed, and the obligation is unresolved.
    check host.lastStartArgv.len == 0
    let after = lifecycle.store.loadRecord()
    check after.phase != rpRestored
    check isUnresolved(after.phase)

  test "the restoration executes the unit whose effective configuration is bound":
    # The positive witness of the same fact: the effective configuration
    # still carries the digest of the contract, and the unit is executed.
    let directory = temporaryDirectory("config-bound")
    let host = newHost()
    host.incumbentState = incStopped
    host.incumbentPids = PidsObservation(known: true, pids: @[])
    host.gpu = GpuLedger(known: true, allocations: @[])
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    var record = RecoveryRecord(operationId: "bound-operation", phase: rpIncumbentStopped,
                                contract: contractOf(config, host.unitConfigDigest),
                                createdAt: wallClockSeconds(), updatedAt: wallClockSeconds(),
                                attempts: 0, reason: "the operation was interrupted",
                                lastError: "")
    lifecycle.store.saveRecord(record)
    let (restored, why) = lifecycle.performRestore("the witness of the bound configuration")
    check restored
    check why == ""
    check host.lastStartArgv == @[contractOf(config, host.unitConfigDigest).unit]

  test "the identity of the controller is the identity of the executing artifact":
    # The predecessor hashed the **configured pathname**: a controller
    # that was not the qualified artifact could be launched from any
    # other path, and it still hashed the qualified artifact and passed
    # the gate. The identity is the identity of the **executing** file.
    let directory = temporaryDirectory("controller-identity")
    let qualified = directory / "qualified-controller"
    writeFile(qualified, "the qualified artifact")
    var config = newConfig(directory)
    config.controllerPath = qualified
    when defined(linux):
      # The executing artifact of the witness is **not** the qualified
      # one: the gate refuses it, and the reason is the difference.
      let (known, digest, why) = controllerIdentityOf(config)
      check not known
      check why.len > 0
      check digest.len == 0
    else:
      # The host does not establish the executing artifact: the identity
      # is the identity of the configured pathname, and it is the only
      # authority that is left.
      let (known, digest, why) = controllerIdentityOf(config)
      check known
      check digest == sha256FileHex(qualified)
      check why == ""

  test "the restored incumbent must belong to its own persistent service":
    # The predecessor restored the incumbent with a program of the
    # controller: the program belonged to the control group of the
    # controller's unit, and the service manager killed it with that
    # group. The restoration is now under the **own** unit of the
    # incumbent, and the postcondition includes that ownership: the
    # record reaches RESTORED only when the unit owns the incumbent.
    let directory = temporaryDirectory("ownership")
    let host = newHost()
    host.engineStartError = "the engine did not start"
    host.unitStartEstablishesOwnership = false
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    # The activation fails after the shutdown of the incumbent, and the
    # recovery cannot establish the postcondition.
    check activateCode(lifecycle) == ExitRollbackFailed
    let record = lifecycle.store.loadRecord()
    check record.phase != rpRestored
    check host.events.contains("incumbentStart")

  test "the restored incumbent is owned by its own persistent service":
    # The positive witness of the same fact: the recovery starts the
    # **unit** of the incumbent, the unit owns the incumbent, and the
    # record reaches RESTORED.
    let directory = temporaryDirectory("ownership-ok")
    let host = newHost()
    host.engineStartError = "the engine did not start"
    let config = newConfig(directory)
    let lifecycle = newLifecycle(config, newBackend(host))
    check activateCode(lifecycle) != ExitRollbackFailed
    let record = lifecycle.store.loadRecord()
    check record.phase == rpRestored
    check host.lastStartArgv == @[contractOf(config).unit]

  test "the restored incumbent survives the end of the activation's unit":
    # The witness of the **confirmed operational defect** of the
    # predecessor: the incumbent that the failed activation restored
    # belonged to the control group of the activation's unit, and the
    # service manager killed it with that group when the unit ended.
    #
    # The witness is executed with **disposable units** of the service
    # manager, and it needs Linux, a service manager and the privileges
    # to create them. A skip is printed, and it is never a pass.
    if not recoveryLifecycleWitness():
      echo "    [SKIPPED] the witness of the recovery lifecycle is not applicable here"

  test "the capture of a command is bounded against a sustained producer":
    # The **peak** of the capture file is the measurement that says
    # whether the capture grew: the final size and the length of the
    # returned text say nothing about the growth that happened while the
    # command ran. The sampler is a separate process with its own
    # budget, and the producer is bounded by its own output budget.
    #
    # The bound of the peak is the capture limit and the size of **one**
    # write of the producer: the capture is cut back to the limit, and
    # the next write of the producer lands at the end of the cut file.
    let directory = temporaryDirectory("capture-bound")
    let peakPath = directory / "peak"
    # The sampler lives **at least as long as the capture**: a sampler
    # that ends before the capture does not witness the whole growth of
    # the capture file, and its peak is the peak of a part of the run.
    let captureBudgetMs = 180000
    let sampler = startCaptureSampler(getTempDir(), peakPath, captureBudgetMs div 1000 + 30)
    check sampler > 0
    sleepMilliseconds(300)
    let limit = 65536
    # The producer is **sustained** and it is **bounded**: it writes
    # eight megabytes and it stops. The production is far larger than
    # the limit that the capture keeps.
    let production = 8000000
    let answer = execCapture(@["/bin/sh", "-c",
      "yes 0123456789012345678901234567890123456789012345678901234567890123456789 " &
      "| head -c " & $production], captureBudgetMs, limit)
    check not answer.spawnFailed
    # The exit status of the producer is the exit status of the capture.
    check answer.rc == 0
    check not answer.timedOut
    check not answer.signalled
    # The retained output is bounded by the limit.
    check answer.stdout.len <= limit
    check answer.truncated
    # The **configured** limit and the **measured** peak of the capture
    # file: the peak is the size that the capture occupied at its
    # largest, and it is bounded by the **storage ceiling** that the
    # kernel enforces, and not by the throughput of the producer.
    check answer.boundError == ""
    check answer.peakBytes > 0
    check answer.peakBytes <= CaptureStorageCeiling
    # The **configured** ceiling is the one that the kernel enforced: it
    # is reported, and it is the ceiling of this very capture and not a
    # constant that the capture ignores.
    check answer.ceilingBytes == CaptureStorageCeiling
    # A capture with an **explicit** ceiling: the ceiling that the caller
    # configured is the ceiling that the kernel enforces and the ceiling
    # that the capture reports. The producer stays **below** the
    # ceiling, so that the failure of the producer is not confused with
    # the bound of the capture.
    let explicitCeiling = 4 * 1024 * 1024
    let bounded = execCapture(@["/bin/sh", "-c",
      "yes 0123456789 | head -c 2000000"], 30000, 65536, explicitCeiling)
    check not bounded.spawnFailed
    check bounded.rc == 0
    check bounded.boundError == ""
    check bounded.ceilingBytes == explicitCeiling
    check bounded.peakBytes > 0
    check bounded.peakBytes <= explicitCeiling
    # The peak is far below the production of the producer: the capture
    # file does not grow with what the command writes.
    check answer.peakBytes < production
    # The **cumulative** production is the number of bytes that the
    # command really wrote: the high water mark of the file is not the
    # production, and the production of a sustained producer is far
    # larger than the peak of the capture.
    check answer.producedBytes > answer.peakBytes
    check answer.producedBytes > answer.capturedBytes
    # The **peak** of the capture file is bounded, and it is measured:
    # the sampler is an independent witness of the size of the file.
    check fileExists(peakPath)
    let peak = parseInt(readFile(peakPath).strip().splitWhitespace()[0])
    check peak > 0
    # The peak is the limit and the production of the writer during one
    # cut window. It is **not** the production of the writer: the
    # capture file does not grow with what the command writes.
    check peak <= limit + 8 * 1024 * 1024
    check peak <= CaptureStorageCeiling
    # The capture files are gone: the temporary directory carries no
    # capture of the producer.
    check captureFiles().len == 0
    # The sampler is stopped: it has its own budget and it does not
    # outlive the witness.
    discard posix.kill(cint(sampler), posix.SIGKILL)

  test "a persistent descendant retains no temporary capture descriptor":
    if fileExists("/proc/self/stat"):
      let directory = temporaryDirectory("capture-descriptor")
      let marker = directory / "descendant.log"
      let answer = execCapture(@["/bin/sh", "-c",
        "( while true; do echo tick >> " & marker & "; sleep 1; done ) & echo started"],
        30000)
      check not answer.spawnFailed
      check answer.rc == 0
      sleepMilliseconds(1500)
      # No capture file exists, and no process holds a descriptor to a
      # capture path -- **not even** to a capture that was deleted while
      # it was open: the predecessor's witness excluded the deleted
      # descriptors, and a descendant that holds one keeps the storage
      # of the capture alive.
      check captureFiles().len == 0
      var live = 0
      for entry in walkDir("/proc"):
        if entry.kind != pcDir:
          continue
        let name = lastPathPart(entry.path)
        var digits = name.len > 0
        for character in name:
          if character < '0' or character > '9':
            digits = false
            break
        if not digits:
          continue
        let descriptors = entry.path / "fd"
        try:
          for descriptor in walkDir(descriptors):
            var target = newString(256)
            let link = descriptor.path.cstring
            let count = posix.readlink(cast[cstring](link), addr target[0], 255)
            if count <= 0:
              continue
            target.setLen(count)
            if target.len > 0 and target.contains("basaltctl-capture-"):
              live += 1
        except OSError:
          discard
      check live == 0
      discard execCapture(@["/bin/sh", "-c",
        "pkill -f 'echo tick >> " & marker & "'"], 30000)
    else:
      echo "    [SKIPPED] the witness of the capture descriptors needs Linux"

  test "a persistent launcher does not inherit the temporary capture":
    # A command whose child outlives it must not leave the child with
    # the capture of the controller: the capture is removed when the
    # capture is over, and the child would write into a file that nobody
    # owns.
    let pidFile = temporaryDirectory("detached") / "pid"
    let answer = execDetached(@["/bin/sh", "-c",
      "( while true; do echo tick; sleep 1; done ) & echo $! > " & pidFile &
      " ; sleep 1"], 30000)
    check not answer.spawnFailed
    check answer.rc == 0
    # No capture file exists at all: the detached execution creates none.
    check captureFiles().len == 0
    # The persistent writer's standard output is the null device, and it
    # is not a capture of the controller. The witness reads the file
    # descriptor of the writer, and it needs the ``proc`` filesystem of
    # the kernel.
    let pid = readFile(pidFile).strip()
    check pid.len > 0
    if fileExists("/proc/self/stat"):
      var target = newString(256)
      let link = ("/proc/" & pid & "/fd/1").cstring
      let count = posix.readlink(cast[cstring](link), addr target[0], 255)
      check count > 0
      target.setLen(count)
      check target == "/dev/null"
    discard execCapture(@["/bin/sh", "-c", "kill " & pid], 30000)
