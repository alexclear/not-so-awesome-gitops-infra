## The host adapter.
##
## The lifecycle procedures talk to the host through this one seam. The
## production adapter runs the real commands; the qualification substitutes
## only the external commands, the clock, the transport and the host
## observations, and it exercises the very same procedures.

import std/[json, os, strutils, options, sequtils, times]
import ./model
import ./util
import ./exec
import ./http
import ./sha256

type
  Backend* = ref object
    incumbentStatus*: proc(): IncumbentState
    incumbentStop*: proc(): string
    incumbentStart*: proc(): string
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

proc residencyFlag(node: JsonNode, name: string): (bool, bool) =
  ## The residency of one component, as the engine reports it. The answer
  ## is a pair: whether the component was reported at all, and whether it
  ## was reported as resident.
  if node == nil or node.kind != JObject:
    return (false, false)
  if not node.hasKey(name):
    return (false, false)
  let child = node[name]
  if child.kind == JBool:
    return (true, child.getBool)
  if child.kind == JObject:
    if child.hasKey("resident"):
      let flag = child["resident"]
      if flag.kind == JBool:
        return (true, flag.getBool)
    if child.hasKey("resident_experts") or child.hasKey("mode"):
      return (true, false)
  (true, false)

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

proc extractResidency*(payload: JsonNode, components: seq[string]): seq[ResidencyComponent] =
  ## The engine's own residency report. The controller accepts a component
  ## as resident only when the engine says so; it never infers residency
  ## from an aggregate memory figure.
  for name in components:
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
    result.add ResidencyComponent(name: name, reported: reported, resident: resident)

# --- the production adapter --------------------------------------------------

proc systemctl(config: Config, args: seq[string]): CommandResult =
  execCapture(@["systemctl"] & args, config.commandTimeoutS * 1000)

proc lockedBytesOf(pid: int): int64 =
  ## The locked memory of one process, in bytes. It is read from the
  ## process's own status and it is never summed into an aggregate that
  ## could be mistaken for a residency proof.
  let path = "/proc/" & $pid & "/status"
  let (present, text) = readFileIfExists(path)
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

  result.incumbentStop = proc(): string =
    let argv = @[config.incumbentPython, config.incumbentControl, "runtime",
                 "stop", "--profile", config.incumbentProfile]
    let answer = execCapture(argv, config.stopTimeoutS * 1000)
    if answer.spawnFailed:
      return "the incumbent's control program could not be started"
    if answer.timedOut:
      return "the incumbent's stop exceeded its budget"
    if answer.rc != 0:
      return "the incumbent did not stop: " & answer.stderr.strip()
    ""

  result.incumbentStart = proc(): string =
    let argv = @[config.incumbentPython, config.incumbentControl, "runtime",
                 "start", "--profile", config.incumbentProfile, "--wait", "1800"]
    let answer = execCapture(argv, config.restoreTimeoutS * 1000)
    if answer.spawnFailed:
      return "the incumbent's control program could not be started"
    if answer.timedOut:
      return "the incumbent's start exceeded its budget"
    if answer.rc != 0:
      return "the incumbent did not start: " & answer.stderr.strip()
    ""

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
    let (present, key) = readFileIfExists(config.engineKeyFile)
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
    identity.residency.components = extractResidency(payload, config.residencyComponents)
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
    let (present, key) = readFileIfExists(config.engineKeyFile)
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
    let (cached, cachedText) = readFileIfExists(cachePath)
    if cached:
      try:
        let node = parseJson(cachedText)
        if node.kind == JObject and node.hasKey("sha256") and
           node["sha256"].kind == JString and node["sha256"].getStr == config.artifactSha256 and
           node.hasKey("size") and node["size"].kind == JInt and int64(node["size"].getInt) == info.size and
           node.hasKey("mtime") and node["mtime"].kind == JInt and int64(node["mtime"].getInt) == info.lastWriteTime.toUnix:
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
                    "mtime": info.lastWriteTime.toUnix, "sha256": digest}
    try:
      writeFileDurable(cachePath, cache.pretty(2) & "\n")
    except IOError:
      discard
    state
