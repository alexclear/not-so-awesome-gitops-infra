## The host adapter.
##
## The lifecycle procedures talk to the host through this one seam. The
## production adapter runs the real commands; the qualification substitutes
## only the external commands, the clock, the transport and the host
## observations, and it exercises the very same procedures.

import std/[json, os, strutils, options, times, posix]
import ./model
import ./util
import ./exec
import ./http
import ./sha256

type
  Backend* = ref object
    incumbentStatus*: proc(): IncumbentState
    incumbentStatusCommand*: proc(argv: seq[string]): IncumbentState
    incumbentStopCommand*: proc(argv: seq[string]): string
    incumbentPidsCommand*: proc(pattern: string): PidsObservation
    incumbentStartCommand*: proc(argv: seq[string]): string
    incumbentPids*: proc(): PidsObservation
    gpuLedger*: proc(): GpuLedger
    engineUnitState*: proc(): EngineUnitState
    engineStart*: proc(): string
    engineStop*: proc(): string
    enginePids*: proc(): PidsObservation
    engineIdentity*: proc(): EngineIdentity
    engineInference*: proc(): InferenceOutcome
    artifactState*: proc(): ArtifactState

# --- the parsing of the host's answers ---------------------------------------

proc parseIncumbentState*(text: string): IncumbentState =
  ## The incumbent's own vocabulary is ``ready``, ``starting``, ``stopped``,
  ## ``failed`` and ``stale``. Only ``ready`` means running and only
  ## ``stopped`` means not running; everything else is **unknown**.
  ##
  ## The words are matched exactly, and a negated word counts: the phrase
  ## "not ready" is not evidence that the incumbent is running.
  let words = tokenizeWords(text)
  if words.len == 0:
    return incUnknown
  for index in 0 ..< words.len:
    if words[index] == "running" and index > 0 and words[index - 1] == "not":
      return incStopped
  if words.contains("stopped"):
    return incStopped
  for index in 0 ..< words.len:
    if words[index] == "ready":
      if isNegatedBefore(words, index):
        return incUnknown
      return incRunning
  incUnknown

proc parsePids*(text: string): (bool, seq[int]) =
  ## Parse a list of process identifiers. A malformed line makes the whole
  ## observation unknown.
  var pids: seq[int] = @[]
  for line in text.splitLines():
    let trimmed = line.strip()
    if trimmed.len == 0:
      continue
    try:
      pids.add parseInt(trimmed)
    except ValueError:
      return (false, @[])
  (true, pids)

proc parseGpuLedger*(text: string): GpuLedger =
  ## Parse the compute applications of the card. A malformed line makes the
  ## observation unknown: a failed discovery is **not** an empty ledger.
  result.known = true
  for line in text.splitLines():
    let trimmed = line.strip()
    if trimmed.len == 0:
      continue
    let parts = trimmed.split(',')
    if parts.len < 2:
      result.known = false
      result.error = "the GPU ledger line is malformed: " & trimmed
      return
    try:
      let pid = parseInt(parts[0].strip())
      let used = parseInt(parts[1].strip())
      result.allocations.add GpuAllocation(pid: pid, usedMemoryMib: used)
    except ValueError:
      result.known = false
      result.error = "the GPU ledger line is malformed: " & trimmed
      return

proc parseEngineUnitState*(text: string): EngineUnitState =
  ## The service manager's own vocabulary. An unknown answer is unknown.
  let answer = text.strip().toLowerAscii
  case answer
  of "active": engActive
  of "inactive", "dead": engInactive
  of "failed": engFailed
  else: engUnknown

proc residencyOf(node: JsonNode, name: string): (bool, bool) =
  ## The residency of one component inside one container node. The answer
  ## is a pair: whether the component was reported at all, and whether it
  ## was reported as resident.
  if node == nil or node.kind != JObject or not node.hasKey(name):
    return (false, false)
  let child = node[name]
  if child.kind == JBool:
    return (true, child.getBool)
  if child.kind == JObject and child.hasKey("resident"):
    let flag = child["resident"]
    if flag.kind == JBool:
      return (true, flag.getBool)
  (true, false)

proc mergeResidency(observed, proven: seq[ResidencyComponent],
                     requirements: seq[ResidencyRequirement]): seq[ResidencyComponent] =
  ## Exactly **one** observation per required component, in the order of
  ## the policy.
  ##
  ## The evidence of the engine's own log is the authority: an explicit
  ## negative of the log is never overridden by the payload, and an
  ## observation that does not establish a tier never establishes it.
  ## The entries that the policy does not name are dropped, and a
  ## component that neither source observed stays indeterminate.
  for requirement in requirements:
    var component = ResidencyComponent(name: requirement.name, reported: false,
                                       state: bsIndeterminate,
                                       requirement: requirement.requirement)
    var fromLog = false
    for other in proven:
      if other.name == requirement.name:
        component = other
        component.requirement = requirement.requirement
        fromLog = true
    for other in observed:
      if other.name == requirement.name:
        if fromLog:
          # Both sources observed it: the log decides, and its explicit
          # negative is never overridden by the payload.
          if component.state == bsNotResident:
            component.state = bsNotResident
            component.resident = false
        else:
          component = other
          component.requirement = requirement.requirement
    component.resident = component.state == bsResident
    result.add component

proc extractResidency*(payload: JsonNode, requirements: seq[ResidencyRequirement]): seq[ResidencyComponent] =
  ## The engine's own residency report. The controller accepts a component
  ## as resident only when the engine says so; it never infers residency
  ## from an aggregate memory figure.
  for requirement in requirements:
    let name = requirement.name
    var reported = false
    var resident = false
    if payload != nil and payload.kind == JObject:
      let (found, flag) = residencyOf(payload, name)
      if found:
        reported = true
        resident = resident or flag
      for container in ["residency", "components", "machine", "engine", "ram"]:
        if payload.hasKey(container):
          let node = payload[container]
          let (found2, flag2) = residencyOf(node, name)
          if found2:
            reported = true
            resident = resident or flag2
          if node.kind == JObject and node.hasKey("ram"):
            let (found3, flag3) = residencyOf(node["ram"], name)
            if found3:
              reported = true
              resident = resident or flag3
    result.add ResidencyComponent(name: name, reported: reported, resident: resident,
                                  state: (if reported: (if resident: bsResident
                                                       else: bsNotResident)
                                          else: bsIndeterminate),
                                  requirement: requirement.requirement)

proc generationOf(text: string): string =
  ## The **current** generation of the engine's log.
  ##
  ## The engine writes its header ("basalt: system: ...") once per
  ## invocation. Everything after the last header belongs to the
  ## invocation that is running now. The observations of the earlier
  ## generations are not evidence about it, and they are never combined
  ## with them.
  var start = 0
  var found = false
  var index = 0
  while index < text.len:
    let lineEnd = text.find('\n', index)
    let stop = if lineEnd < 0: text.len else: lineEnd
    let line = text[index ..< stop]
    if line.contains("basalt: system:"):
      start = if lineEnd < 0: text.len else: lineEnd + 1
      found = true
    if lineEnd < 0:
      break
    index = lineEnd + 1
  if not found:
    return ""
  text[start .. ^1]

proc numberAfter(words: seq[string], anchor: string): int =
  ## The first integer that follows an anchor in a line.
  for index in 0 ..< words.len:
    if words[index] == anchor and index + 1 < words.len:
      try:
        return parseInt(words[index + 1])
      except ValueError:
        return 0
  0

proc residencyFromLog*(path: string, requirements: seq[ResidencyRequirement]): seq[ResidencyComponent] =
  ## The residency of the engine, from the engine's **own** evidence.
  ##
  ## The pinned v0.5.7 engine states its placement in its start-up log,
  ## and each statement has exactly one meaning:
  ##
  ##   "PLE table ... locked in RAM (--ple-io ram)"   the table is locked
  ##                                                  in RAM
  ##   "PLE table ... loaded (not locked) (...)"      the table is mapped
  ##                                                  but not locked
  ##   "the SSD is kept awake while rows are read"    the table is read
  ##                                                  from the drive
  ##   "expert cache N slots, X GiB of VRAM"          the GPU cache's size
  ##   "pre-filled N of N slots"                      the GPU cache's
  ##                                                  occupancy
  ##   "expert arena: ..."                            the experts are in a
  ##                                                  RAM arena
  ##   "cache complement ready: resident X GiB"       a RAM-backed
  ##                                                  complement
  ##   "experts via mmap (--mmap-experts)"            the experts are read
  ##                                                  from the model file
  ##
  ## The tiers are distinguished, the row count of the PLE table proves
  ## nothing about its backing, and a GPU cache never establishes the
  ## RAM backing of the experts that it does not hold. An observation
  ## that does not establish a tier is **indeterminate**, and it never
  ## authorises anything.
  let (present, text) = readFileOptional(path)
  var generation = ""
  if present:
    generation = generationOf(text)
  var pleLockedInRam = false
  var pleMappedNotLocked = false
  var pleDirect = false
  var pleTable = false
  var gpuCache = false
  var gpuCacheSlots = 0
  var prefilled = 0
  var prefilledTotal = 0
  var arena = false
  var complementAnnounced = false
  var complementResident = 0.0
  var complementPinned = 0.0
  var fileBacked = false
  var fileBackedPartial = false
  for line in generation.splitLines():
    let trimmed = line.strip()
    if trimmed.len == 0:
      continue
    let words = trimmed.splitWhitespace()
    if trimmed.contains("PLE table ") and trimmed.contains("(--ple-io ram)"):
      if trimmed.contains("locked in RAM"):
        pleLockedInRam = true
      elif trimmed.contains("loaded (not locked)"):
        pleMappedNotLocked = true
    if trimmed.contains("the SSD is kept awake while rows are read"):
      # The keep-alive of the drive is the engine's own statement that
      # the table is read from the drive: it contradicts a RAM backing.
      pleDirect = true
    if trimmed.contains("SSD keep-alive off"):
      pleDirect = true
    if trimmed.contains("PLE on, table"):
      # The row count is the size of the table, not its backing.
      pleTable = true
    if trimmed.contains("expert cache") and trimmed.contains("of VRAM"):
      gpuCache = true
      gpuCacheSlots = numberAfter(words, "cache")
    if trimmed.contains("pre-filled"):
      prefilled = numberAfter(words, "pre-filled")
      prefilledTotal = numberAfter(words, "of")
    if trimmed.contains("expert arena:"):
      arena = true
    if trimmed.contains("cache complement ready:"):
      # The figures follow the words "resident" and "pinned" of the
      # outcome, and the **last** occurrence of each word is the figure
      # of the complement: the line names the kind of the complement
      # first ("mapped pinned cache complement ready: ...").
      let resident = trimmed.rfind("resident ")
      if resident >= 0:
        let words = trimmed[resident + 8 .. ^1].splitWhitespace()
        if words.len > 0:
          try:
            complementResident = parseFloat(words[0])
          except ValueError:
            complementResident = 0.0
      let pinned = trimmed.rfind("pinned ")
      if pinned >= 0:
        let words = trimmed[pinned + 7 .. ^1].splitWhitespace()
        if words.len > 0:
          try:
            complementPinned = parseFloat(words[0])
          except ValueError:
            complementPinned = 0.0
    if trimmed.contains("cache complement") and trimmed.contains("allocating"):
      # The allocation was announced; its outcome is not established yet.
      complementAnnounced = true
    if trimmed.contains("experts via mmap"):
      fileBacked = true
    if trimmed.contains("are read from the file when lent"):
      fileBacked = true
      fileBackedPartial = true
  for requirement in requirements:
    let name = requirement.name
    var component = ResidencyComponent(name: name, reported: false,
                                       state: bsIndeterminate, evidence: "",
                                       requirement: requirement.requirement)
    case name
    of "experts_gpu":
      if gpuCache and prefilled > 0 and gpuCacheSlots > 0 and prefilled >= gpuCacheSlots:
        component.reported = true
        component.state = bsResident
        component.evidence = "the expert cache holds " & $prefilled & " of " &
                             $gpuCacheSlots & " slots in VRAM"
      elif gpuCache:
        component.reported = true
        component.state = bsIndeterminate
        component.evidence = "the expert cache exists, but its occupancy is not established"
      else:
        component.evidence = "the engine reported no expert cache"
    of "experts_ram":
      if arena:
        component.reported = true
        component.state = bsResident
        component.evidence = "the experts are in a RAM arena"
      elif complementResident > 0.0:
        component.reported = true
        component.state = bsResident
        component.evidence = "a RAM cache complement holds " & $complementResident &
                             " GiB (" & $complementPinned & " GiB pinned)"
      elif complementAnnounced:
        component.reported = true
        component.state = bsIndeterminate
        component.evidence = "a RAM cache complement was announced; its residency is not established"
      elif fileBackedPartial:
        component.reported = true
        component.state = bsNotResident
        component.evidence = "the experts that the RAM cannot hold are read from the file"
      else:
        component.evidence = "the engine reported no RAM backing of the experts"
    of "experts_file":
      if fileBacked:
        component.reported = true
        component.state = bsResident
        component.evidence = "the experts are read from the model file"
      elif arena:
        component.reported = true
        component.state = bsNotResident
        component.evidence = "the experts come from the RAM arena"
      else:
        component.evidence = "the engine reported no file-backed expert tier"
    of "ple_ram":
      if pleLockedInRam:
        component.reported = true
        component.state = bsResident
        component.evidence = "the PLE table is locked in RAM"
      elif pleMappedNotLocked:
        component.reported = true
        component.state = bsNotResident
        component.evidence = "the PLE table is mapped but not locked"
      elif pleDirect:
        component.reported = true
        component.state = bsNotResident
        component.evidence = "the PLE table is read from the drive"
      elif pleTable:
        component.reported = true
        component.state = bsIndeterminate
        component.evidence = "the PLE table exists; its backing is not established"
      else:
        component.evidence = "the engine reported no PLE table"
    of "ple_mmap":
      if pleLockedInRam or pleMappedNotLocked:
        component.reported = true
        component.state = bsResident
        component.evidence = "the PLE table is mapped"
      elif pleDirect:
        component.reported = true
        component.state = bsNotResident
        component.evidence = "the PLE table is read from the drive"
      else:
        component.evidence = "the engine reported no PLE mapping"
    of "ple_direct":
      if pleDirect:
        component.reported = true
        component.state = bsResident
        component.evidence = "the PLE table is read from the drive"
      elif pleLockedInRam or pleMappedNotLocked:
        component.reported = true
        component.state = bsNotResident
        component.evidence = "the PLE table is mapped, not read from the drive"
      else:
        component.evidence = "the engine reported no PLE read mode"
    else:
      component.evidence = "the component " & name & " is not known to the controller"
    component.resident = component.state == bsResident
    result.add component

# --- the production adapter --------------------------------------------------

proc systemctl(config: Config, args: seq[string]): CommandResult =
  execCapture(@["systemctl"] & args, config.commandTimeoutS * 1000)

proc lockedBytesOf(pid: int): int64 =
  ## The locked memory of one process, in bytes. It is read from the
  ## process's own status and it is never summed into an aggregate that
  ## could be mistaken for a residency proof.
  let path = "/proc/" & $pid & "/status"
  let (present, text) = readFileOptional(path)
  if not present:
    return 0
  for line in text.splitLines():
    if line.startsWith("VmLck:"):
      let parts = line.splitWhitespace()
      if parts.len >= 2:
        try:
          return int64(parseInt(parts[1])) * 1024
        except ValueError:
          return 0
  0

proc processStartEpoch(pid: int): (bool, float) =
  ## The moment at which the process started, in the wall clock.
  ##
  ## It is the identity of the invocation: two invocations of the engine
  ## are two processes, and the modification time of the log alone does
  ## not say which of them wrote it.
  let (bootPresent, bootText) = readFileOptional("/proc/stat")
  if not bootPresent:
    return (false, 0.0)
  var boot = 0.0
  for line in bootText.splitLines():
    if line.startsWith("btime "):
      try:
        boot = parseFloat(line[6 .. ^1].strip())
      except ValueError:
        discard
  if boot <= 0.0:
    return (false, 0.0)
  let (present, stat) = readFileOptional("/proc/" & $pid & "/stat")
  if not present:
    return (false, 0.0)
  let close = stat.rfind(')')
  if close < 0:
    return (false, 0.0)
  let fields = stat[close + 1 .. ^1].splitWhitespace()
  # the fields after the command name start at the third field of the
  # line, and the start time is the twenty-second
  if fields.len < 20:
    return (false, 0.0)
  try:
    let ticks = parseFloat(fields[19])
    (true, boot + ticks / 100.0)
  except ValueError:
    (false, 0.0)

proc unitInvocation(config: Config): (bool, int, float) =
  ## The identity of the engine's current invocation: its main process
  ## and the moment that process started. An **unknown** identity
  ## authorises nothing: without it, the evidence of the log cannot be
  ## attributed to the invocation that is running now.
  let answer = systemctl(config, @["show", config.engineUnit, "-p", "MainPID", "--value"])
  if answer.spawnFailed or answer.timedOut or answer.rc != 0:
    return (false, 0, 0.0)
  var pid = 0
  try:
    pid = parseInt(answer.stdout.strip())
  except ValueError:
    discard
  if pid <= 0:
    return (false, 0, 0.0)
  let (known, started) = processStartEpoch(pid)
  if not known:
    return (false, pid, 0.0)
  (true, pid, started)

proc unitStartEpoch(config: Config): (bool, float) =
  ## The moment at which the engine's unit started, in the wall clock.
  ## It is what binds the log's evidence to the invocation that is
  ## running now.
  let answer = systemctl(config, @["show", config.engineUnit, "-p",
                                   "ExecMainStartTimestamp", "--value"])
  if answer.spawnFailed or answer.timedOut or answer.rc != 0:
    return (false, 0.0)
  let words = answer.stdout.strip().splitWhitespace()
  if words.len < 3:
    return (false, 0.0)
  try:
    let moment = parse("yyyy-MM-dd HH:mm:ss", words[1] & " " & words[2], utc())
    (true, moment.toTime.toUnix.float)
  except ValueError:
    (false, 0.0)

proc fileIdentity(path: string): string =
  ## The identity of a file: its device, its inode, its size and the
  ## nanosecond resolution of its modification time. It is what binds a
  ## cached verification to the file that was verified.
  var info: posix.Stat
  if posix.stat(path.cstring, info) != 0:
    return ""
  result = $info.st_dev & ":" & $info.st_ino & ":" & $info.st_size
  when posix.StatHasNanoseconds:
    result.add ":" & $int64(info.st_mtim.tv_sec) & ":" & $int64(info.st_mtim.tv_nsec)
  else:
    result.add ":" & $info.st_mtime

proc descendantsOf(pid: int): seq[int] =
  var frontier = @[pid]
  var seen: seq[int] = @[]
  while frontier.len > 0:
    let current = frontier.pop()
    let answer = execCapture(@["pgrep", "-P", $current], 30000)
    if answer.rc != 0:
      continue
    let (known, pids) = parsePids(answer.stdout)
    if not known:
      continue
    for child in pids:
      if child notin seen:
        seen.add child
        frontier.add child
  seen

proc unitPids(config: Config): PidsObservation =
  ## The processes of the engine's own unit. The count is taken from the
  ## unit's control group, so that a global process count cannot be
  ## mistaken for the engine's own.
  let group = systemctl(config, @["show", config.engineUnit, "-p", "ControlGroup", "--value"])
  if group.spawnFailed or group.timedOut:
    return PidsObservation(known: false, error: "the control group could not be read")
  if group.rc != 0:
    # A failed query is **not** an empty control group: an unknown
    # observation must never authorise the release of the resource.
    return PidsObservation(known: false,
      error: "the control group could not be read: the query failed with " & $group.rc)
  let path = group.stdout.strip()
  if path.len > 0:
    let procs = "/sys/fs/cgroup" / path.strip(chars = {'/'}) / "cgroup.procs"
    let (present, text) = readFileIfExists(procs)
    if present:
      let (known, pids) = parsePids(text)
      if not known:
        return PidsObservation(known: false, error: "the control group's process list is malformed")
      return PidsObservation(known: true, pids: pids)
  let main = systemctl(config, @["show", config.engineUnit, "-p", "MainPID", "--value"])
  if main.spawnFailed or main.timedOut:
    return PidsObservation(known: false, error: "the main process could not be read")
  if main.rc != 0:
    return PidsObservation(known: false,
      error: "the main process could not be read: the query failed with " & $main.rc)
  let value = main.stdout.strip()
  if value.len == 0:
    return PidsObservation(known: true, pids: @[])
  try:
    let pid = parseInt(value)
    if pid == 0:
      return PidsObservation(known: true, pids: @[])
    PidsObservation(known: true, pids: @[pid])
  except ValueError:
    PidsObservation(known: false, error: "the main process is malformed: " & value)

proc residencyComponents*(payload: JsonNode, config: Config, logPath: string,
                          invocationKnown: bool, startedAt: float): seq[ResidencyComponent] =
  ## The residency of the engine: the extraction of its own status
  ## surface, the evidence of its own start-up log, and the merger that
  ## leaves exactly one observation per required component.
  ##
  ## The evidence of the log belongs to the invocation that is running
  ## now: the identity of that invocation must be established, and the
  ## log must not be older than it. The modification time of the file
  ## alone is not the identity of the invocation.
  let requirements = config.residencyRequirements
  var observed = extractResidency(payload, requirements)
  var proven: seq[ResidencyComponent] = @[]
  if logPath.len > 0:
    var reason = ""
    if not invocationKnown:
      reason = "the identity of the engine's invocation is not established"
    elif not fileExists(logPath):
      reason = "the engine's log is not readable"
    else:
      let written = getFileInfo(logPath).lastWriteTime.toUnix.float
      if written + 1.0 < startedAt:
        reason = "the engine's log is older than the invocation that is running now"
    if reason.len > 0:
      for requirement in requirements:
        observed.add ResidencyComponent(name: requirement.name, reported: false,
          state: bsIndeterminate, requirement: requirement.requirement,
          evidence: reason)
    else:
      proven = residencyFromLog(logPath, requirements)
  mergeResidency(observed, proven, requirements)

proc residencyEvidence*(payload: JsonNode, config: Config,
                        logPath: string): seq[ResidencyComponent] =
  ## The residency of the engine, bound to the invocation that the
  ## service manager is running now.
  let (known, _, started) = unitInvocation(config)
  residencyComponents(payload, config, logPath, known, started)

proc newHostBackend*(config: Config): Backend =
  ## The real host: the service manager, the incumbent's own control
  ## program, the card and the engine's own surface.
  new(result)

  result.incumbentStatus = proc(): IncumbentState =
    let argv = @[config.incumbentPython, config.incumbentControl, "runtime",
                 "status", "--profile", config.incumbentProfile]
    let answer = execCapture(argv, config.commandTimeoutS * 1000)
    if answer.spawnFailed or answer.timedOut:
      return incUnknown
    if answer.rc != 0:
      return incUnknown
    parseIncumbentState(answer.stdout & " " & answer.stderr)

  result.incumbentStopCommand = proc(argv: seq[string]): string =
    ## The incumbent is stopped with the **persisted** recovery contract's
    ## own command, for the same reason that its restoration is: a
    ## configuration drift must not change the target of the contract.
    if argv.len == 0:
      return "the recovery contract carries no stop command"
    let answer = execCapture(argv, config.stopTimeoutS * 1000)
    if answer.spawnFailed:
      return "the incumbent's control program could not be started"
    if answer.timedOut:
      return "the incumbent's stop exceeded its budget"
    if answer.rc != 0:
      return "the incumbent did not stop: " & answer.stderr.strip()
    ""

  result.incumbentStartCommand = proc(argv: seq[string]): string =
    ## The incumbent is restored with the **persisted** recovery contract.
    ## The command vector is the one that was stored with the operation;
    ## it is never rebuilt from the configuration that happens to be
    ## loaded now, so a configuration drift cannot change the target of
    ## the restoration.
    if argv.len == 0:
      return "the recovery contract carries no restoration command"
    let answer = execCapture(argv, config.restoreTimeoutS * 1000)
    if answer.spawnFailed:
      return "the incumbent's control program could not be started"
    if answer.timedOut:
      return "the incumbent's start exceeded its budget"
    if answer.rc != 0:
      return "the incumbent did not start: " & answer.stderr.strip()
    ""

  result.incumbentStatusCommand = proc(argv: seq[string]): IncumbentState =
    ## The incumbent's own control program, with the command vector of
    ## the **persisted** recovery contract: the status that the
    ## restoration reads is the status of the profile that the contract
    ## names, not the status of the profile that is configured now.
    if argv.len == 0:
      return incUnknown
    let answer = execCapture(argv, config.commandTimeoutS * 1000)
    if answer.spawnFailed or answer.timedOut:
      return incUnknown
    if answer.rc != 0:
      return incUnknown
    parseIncumbentState(answer.stdout & " " & answer.stderr)

  result.incumbentPidsCommand = proc(pattern: string): PidsObservation =
    ## The incumbent's processes, with the pattern of the **persisted**
    ## recovery contract.
    if pattern.len == 0:
      return PidsObservation(known: false, error: "the recovery contract carries no process pattern")
    let answer = execCapture(@["pgrep", "-f", pattern], 30000)
    if answer.spawnFailed:
      return PidsObservation(known: false, error: "pgrep could not be started")
    if answer.rc == 1:
      return PidsObservation(known: true, pids: @[])
    if answer.rc != 0:
      return PidsObservation(known: false, error: "pgrep failed with " & $answer.rc)
    let (known, pids) = parsePids(answer.stdout)
    if not known:
      return PidsObservation(known: false, error: "the process list is malformed")
    PidsObservation(known: true, pids: pids)

  result.incumbentPids = proc(): PidsObservation =
    let answer = execCapture(@["pgrep", "-f", config.incumbentProcessMatch], 30000)
    if answer.spawnFailed:
      return PidsObservation(known: false, error: "pgrep could not be started")
    if answer.rc == 1:
      return PidsObservation(known: true, pids: @[])
    if answer.rc != 0:
      return PidsObservation(known: false, error: "pgrep failed with " & $answer.rc)
    let (known, pids) = parsePids(answer.stdout)
    if not known:
      return PidsObservation(known: false, error: "the process list is malformed")
    PidsObservation(known: true, pids: pids)

  result.gpuLedger = proc(): GpuLedger =
    let argv = @["nvidia-smi", "--query-compute-apps=pid,used_memory",
                 "--format=csv,noheader,nounits"]
    let answer = execCapture(argv, config.commandTimeoutS * 1000)
    if answer.spawnFailed or answer.timedOut:
      return GpuLedger(known: false, error: "the GPU discovery could not be run")
    if answer.rc != 0:
      return GpuLedger(known: false,
        error: "the GPU discovery failed with " & $answer.rc & ": " & answer.stderr.strip())
    parseGpuLedger(answer.stdout)



  result.engineUnitState = proc(): EngineUnitState =
    let answer = systemctl(config, @["is-active", config.engineUnit])
    if answer.spawnFailed or answer.timedOut:
      return engUnknown
    # ``is-active`` answers 0 for an active unit, 3 for an inactive one and
    # 4 for a failed one. Anything else is a failed query, not a state.
    if answer.rc != 0 and answer.rc != 3 and answer.rc != 4:
      return engUnknown
    parseEngineUnitState(answer.stdout)

  result.engineStart = proc(): string =
    let answer = systemctl(config, @["start", config.engineUnit])
    if answer.spawnFailed:
      return "the service manager could not be started"
    if answer.timedOut:
      return "the engine's unit did not start within its budget"
    if answer.rc != 0:
      return "the engine's unit did not start: " & answer.stderr.strip()
    ""

  result.engineStop = proc(): string =
    let answer = systemctl(config, @["stop", config.engineUnit])
    if answer.spawnFailed:
      return "the service manager could not be started"
    if answer.timedOut:
      return "the engine's unit did not stop within its budget"
    if answer.rc != 0:
      return "the engine's unit did not stop: " & answer.stderr.strip()
    ""

  result.enginePids = proc(): PidsObservation =
    unitPids(config)

  result.engineIdentity = proc(): EngineIdentity =
    let (present, key) = readFileOptional(config.engineKeyFile)
    if not present:
      return EngineIdentity(observed: false, error: "the API key file is not readable")
    let headers = @["Authorization: Bearer " & key.strip()]
    let answer = httpRequest("GET", config.engineBaseUrl, "/v1/status", headers, "",
                              config.httpTimeoutMs)
    if not answer.ok:
      return EngineIdentity(observed: false, error: answer.error)
    var payload: JsonNode
    try:
      payload = parseJson(answer.body)
    except JsonParsingError as error:
      return EngineIdentity(observed: false, error: "the status payload is malformed: " & error.msg)
    if answer.status != 200:
      return EngineIdentity(observed: false, error: "the status surface answered " & $answer.status)
    var identity = EngineIdentity(observed: true)
    identity.loaded = payload.kind == JObject and payload.hasKey("loaded") and
      payload["loaded"].kind == JBool and payload["loaded"].getBool
    if payload.kind == JObject:
      if payload.hasKey("model") and payload["model"].kind == JString:
        identity.model = payload["model"].getStr
      elif payload.hasKey("alias") and payload["alias"].kind == JString:
        identity.model = payload["alias"].getStr
      var contextValue = 0
      if payload.hasKey("context"):
        let context = payload["context"]
        if context.kind == JObject:
          if context.hasKey("max_positions") and context["max_positions"].kind == JInt:
            contextValue = context["max_positions"].getInt
          elif context.hasKey("native") and context["native"].kind == JInt:
            contextValue = context["native"].getInt
        elif context.kind == JInt:
          contextValue = context.getInt
      identity.maxContext = contextValue
    identity.residency.components = residencyEvidence(payload, config,
                                                       config.engineLogPath)
    let pids = unitPids(config)
    if pids.known:
      for pid in pids.pids:
        identity.residency.servePids.add pid
        for child in descendantsOf(pid):
          identity.residency.servePids.add child
          identity.residency.serveLockedBytes += lockedBytesOf(child)
        identity.residency.serveLockedBytes += lockedBytesOf(pid)
    identity

  result.engineInference = proc(): InferenceOutcome =
    let (present, key) = readFileOptional(config.engineKeyFile)
    if not present:
      return InferenceOutcome(ok: false, status: 0, detail: "the API key file is not readable")
    let body = %* {"model": config.engineModel,
                   "messages": [{"role": "user", "content": "Reply with the single word: ready"}],
                   "max_tokens": 8, "temperature": 0, "stream": false}
    let headers = @["Authorization: Bearer " & key.strip(),
                    "Content-Type: application/json"]
    let answer = httpRequest("POST", config.engineBaseUrl, "/v1/chat/completions",
                              headers, body.pretty(0), config.httpTimeoutMs)
    if not answer.ok:
      return InferenceOutcome(ok: false, status: 0, detail: answer.error)
    if answer.status != 200:
      return InferenceOutcome(ok: false, status: answer.status, detail: "the inference was refused")
    try:
      let payload = parseJson(answer.body)

      let choices = if payload.kind == JObject and payload.hasKey("choices"): payload["choices"] else: nil
      if choices == nil or choices.kind != JArray or choices.len == 0:
        return InferenceOutcome(ok: false, status: answer.status, detail: "the answer carries no choice")
      let first = choices[0]
      var content = ""
      if first.kind == JObject and first.hasKey("message") and
         first["message"].kind == JObject and first["message"].hasKey("content") and
         first["message"]["content"].kind == JString:
        content = first["message"]["content"].getStr
      if content.strip().len == 0:
        return InferenceOutcome(ok: false, status: answer.status,
                                detail: "the answer carries no content")
      InferenceOutcome(ok: true, status: answer.status, detail: "the engine answered")
    except JsonParsingError as error:
      InferenceOutcome(ok: false, status: answer.status, detail: "the answer is malformed: " & error.msg)
  result.artifactState = proc(): ArtifactState =
    if config.artifactPath.len == 0:
      return ArtifactState(present: false, verified: false, reason: "no model pack is configured")
    if not fileExists(config.artifactPath):
      return ArtifactState(present: false, verified: false, reason: "the model pack is missing")
    let info = getFileInfo(config.artifactPath)
    var state = ArtifactState(present: true, size: info.size)
    if config.artifactSize > 0 and info.size != config.artifactSize:
      state.reason = "the model pack has the size " & $info.size &
                    " and the expected size is " & $config.artifactSize
      return state
    if config.artifactSha256.len == 0:
      state.reason = "no expected digest is configured for the model pack"
      return state
    let cachePath = config.stateDir / "artifact-verified.json"
    let identity = fileIdentity(config.artifactPath)
    if identity.len == 0:
      state.reason = "the identity of the model pack could not be established"
      return state
    let (cached, cachedText) = readFileOptional(cachePath)
    if cached:
      try:
        let node = parseJson(cachedText)
        if node.kind == JObject and node.hasKey("sha256") and
           node["sha256"].kind == JString and node["sha256"].getStr == config.artifactSha256 and
           node.hasKey("size") and node["size"].kind == JInt and int64(node["size"].getInt) == info.size and
           node.hasKey("identity") and node["identity"].kind == JString and
           node["identity"].getStr == identity:
          # The cache is bound to the identity of the file itself: its
          # device, its inode, its size and the nanosecond resolution of
          # its modification time. The second-resolution modification time
          # of the predecessor was too weak: a pack could be replaced
          # inside one second and the cache would still accept it.
          state.verified = true
          state.sha256 = config.artifactSha256
          state.reason = "the model pack was verified before and it did not change"
          return state
      except JsonParsingError:
        discard
    let digest = sha256FileHex(config.artifactPath)
    state.sha256 = digest
    if digest != config.artifactSha256:
      state.reason = "the model pack has the digest " & digest &
                    " and the expected digest is " & config.artifactSha256
      return state
    state.verified = true
    state.reason = "the model pack matches the expected digest"
    let cache = %* {"path": config.artifactPath, "size": info.size,
                    "identity": identity, "sha256": digest}
    try:
      writeFileDurable(cachePath, cache.pretty(2) & "\n")
    except IOError:
      discard
    state
