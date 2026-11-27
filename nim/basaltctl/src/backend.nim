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
    ## The **persistent service** of the incumbent. The restoration starts
    ## this unit and not a program of the controller: a program that the
    ## controller starts belongs to the controller's own control group,
    ## and the service manager kills that group when the controller's
    ## unit ends. The incumbent must be restored under its **own**
    ## ownership, and the unit is that ownership.
    incumbentUnitStart*: proc(unit: string): string
    incumbentUnitStop*: proc(unit: string): string
    incumbentUnitState*: proc(unit: string): EngineUnitState
    ## Whether the unit owns the given processes: the control group of
    ## the unit must be the control group of every one of them.
    ##
    ## The three answers are distinguished: an **owned** unit, a
    ## **positively external** ownership (the processes belong to another
    ## control group, and that is established), and an **unknown**
    ## ownership (the control group could not be read). An unknown
    ## ownership authorises no mutation at all.
    incumbentUnitOwns*: proc(unit: string, pids: seq[int]): OwnershipResult
    ## The digest of the **effective execution configuration** of a unit:
    ## the command that the unit really starts and the command that it
    ## really stops. The restoration may only execute a unit whose
    ## effective configuration still carries the digest of the contract.
    incumbentUnitConfig*: proc(unit: string): UnitConfig
    ## The identity of the **installed controller**: the digest of the
    ## executable that is running, and the reason when it could not be
    ## established.
    controllerIdentity*: proc(): (bool, string, string)
    incumbentPids*: proc(): PidsObservation
    gpuLedger*: proc(): GpuLedger
    engineUnitState*: proc(): EngineUnitState
    engineStart*: proc(): string
    engineStop*: proc(): string
    enginePids*: proc(): PidsObservation
    engineIdentity*: proc(): EngineIdentity
    engineInference*: proc(): InferenceOutcome
    artifactState*: proc(): ArtifactState
    ## The **invocation-specific boundary** of the engine's own log.
    ##
    ## It is established **before** the engine is started: the size of
    ## the log at that moment is the exact place at which the invocation
    ## that is running now began to write. It is never discovered
    ## afterwards by looking for the last historical header.
    ##
    ## A boundary of **-1** means that no boundary was established, and
    ## the evidence of the residency is then **absent**: the log is
    ## never read whole and the observations of an unknown generation are
    ## never used.
    logBoundary*: int64
    ## The path of the log whose boundary was established.
    logBoundaryPath*: string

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

proc generationOffsetOf(text: string): int64 =
  ## The byte offset at which the **current** generation of the engine's
  ## log begins.
  ##
  ## The engine writes its header ("basalt: system: ...") once per
  ## invocation, and everything after the **last** header belongs to the
  ## invocation that is running now. The offset of that header is the
  ## exact boundary of the invocation inside the shared, append-only log.
  ##
  ## A modification time is **not** a boundary: every writer of the file
  ## shares it, and it cannot say where one invocation's writing ended
  ## and the next one began. The header is a **content** boundary, and it
  ## is the engine's own.
  var offset = 0'i64
  var start = 0
  var found = false
  var index = 0
  while index < text.len:
    let lineEnd = text.find('\n', index)
    let stop = if lineEnd < 0: text.len else: lineEnd
    let line = text[index ..< stop]
    if line.contains("basalt: system:"):
      start = if lineEnd < 0: text.len else: lineEnd + 1
      offset = int64(start)
      found = true
    if lineEnd < 0:
      break
    index = lineEnd + 1
  if not found:
    return -1'i64
  offset

proc generationOf*(text: string): string =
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

proc residencyFromLogText*(text: string, requirements: seq[ResidencyRequirement]): seq[ResidencyComponent] =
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
  ##   "expert tiers: ... files N blobs M.M MB read"  the engine's own count
  ##                                                  of the expert blobs
  ##                                                  that were read from
  ##                                                  the file
  ##
  ## The tiers are distinguished, the row count of the PLE table proves
  ## nothing about its backing, and a GPU cache never establishes the
  ## RAM backing of the experts that it does not hold. An observation
  ## that does not establish a tier is **indeterminate**, and it never
  ## authorises anything.
  ##
  ## A **file mapping** and a **storage fallback** are two different
  ## things, and they are never confused: the mapping is the source of
  ## the experts and it is allowed, and the fallback is the engine's own
  ## count of the blobs that had to be read from the drive, and it is
  ## forbidden. A partial complement residency is never a full one.
  var generation = generationOf(text)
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
  # The **authoritative** counters of the nonresident storage fallback.
  #
  # The pinned v0.5.7 engine states them at the end of every request:
  #
  #   expert tiers: GPU N hits this request; since the start RAM N blobs,
  #                 files N blobs M.M MB read
  #
  # The "files N blobs" and the "M.M MB read" are the engine's own count
  # of the expert blobs that had to be **read from the file** instead of
  # being served from the RAM tier or the GPU cache. A file mapping is
  # allowed and it is not this counter: the mapping is the *source*, and
  # this counter is the *fallback*. A zero here is the engine's own
  # statement that nothing fell back to the drive.
  var fallbackBlobs = -1
  var fallbackBytes = -1.0
  var fallbackReported = false
  # A counter that was reported and could not be read. It is **not** an
  # absence: it is a contradiction, and it fails closed.
  var fallbackMalformed = false
  # The **start-up** statement of the same fact.
  #
  # The per-request counter ("expert tiers: ... files N blobs M.M MB
  # read") is emitted when a request is served, and the readiness of the
  # engine is established **before** the first request. The engine
  # therefore states the same fact at start-up, and the two agree:
  #
  #   "resident RAM mode: ... adaptive swaps exchange them with the GPU
  #    cache (no file reads)"          nothing is read from the file
  #   "experts live in VRAM ..., RAM ... (80%), file (SSD) 0.0 GiB (0%)"
  #                                     the file tier is empty
  #
  # The start-up statement is the authority of the readiness, and the
  # per-request counter corroborates it afterwards.
  var startupNoFileReads = false
  var startupFileGib = -1.0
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
    if trimmed.contains("resident RAM mode:") and trimmed.contains("no file reads"):
      # The engine's own start-up statement that the adaptive swaps
      # exchange the experts with the GPU cache and that nothing is read
      # from the file.
      startupNoFileReads = true
    if trimmed.contains("file (SSD)"):
      # The engine's own start-up statement of the size of the file tier:
      #
      #   experts live in VRAM 9.2 GiB (20%), peer GPU 0.0 GiB (0%),
      #   RAM 37.6 GiB (80%), file (SSD) 0.0 GiB (0%); 46.8 GiB in all
      #
      # The figure of the file tier is the authority of the fallback at
      # start-up, and it is zero when nothing fell back to the drive.
      let ssdAt = trimmed.find("file (SSD)")
      if ssdAt >= 0:
        let after = trimmed[ssdAt + "file (SSD)".len .. ^1].splitWhitespace()
        if after.len >= 1:
          try:
            startupFileGib = parseFloat(after[0])
          except ValueError:
            startupFileGib = -1.0
    if trimmed.contains("expert tiers:"):
      # The engine's own count of the fallback to the file:
      #
      #   expert tiers: GPU N hits this request; since the start RAM N
      #                 blobs, files N blobs M.M MB read
      #
      # The counter is taken from the **last** statement of the
      # generation, because it is a running count: the last one is the
      # count of the invocation that is running now.
      #
      # A **malformed** counter is a counter that was **reported** and
      # could not be read. The predecessor set it to "unknown" and then
      # fell through to the start-up statement, and the start-up
      # statement was then used as if it were the per-request counter.
      # A malformed counter now **fails closed**: the fallback is
      # indeterminate, and it never authorises anything.
      let filesAt = trimmed.find("files ")
      if filesAt >= 0:
        let after = trimmed[filesAt + 6 .. ^1].splitWhitespace()
        fallbackReported = true
        if after.len < 3:
          # The statement of the counter is there, but its figures are
          # not: the counter is malformed.
          fallbackMalformed = true
          fallbackBlobs = -1
          fallbackBytes = -1.0
        else:
          try:
            fallbackBlobs = parseInt(after[0])
          except ValueError:
            fallbackMalformed = true
            fallbackBlobs = -1
          try:
            fallbackBytes = parseFloat(after[2])
          except ValueError:
            fallbackMalformed = true
            fallbackBytes = -1.0
          if fallbackBlobs < 0 or fallbackBytes < 0.0:
            # A negative figure is not a count of anything.
            fallbackMalformed = true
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
      if fileBackedPartial:
        # A **partial** complement is never a full residency. The engine
        # itself says that the experts that the RAM cannot hold are read
        # from the file, and that is a fallback whatever the size of the
        # complement is. The predecessor took the size of the complement
        # first and reported a full residency, and the size of a partial
        # complement was then used as the proof of a complete one.
        component.reported = true
        component.state = bsNotResident
        component.evidence = "the experts that the RAM cannot hold are read from the file"
      elif arena:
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
      else:
        component.evidence = "the engine reported no RAM backing of the experts"
    of "experts_file":
      # The file mapping of the experts is **allowed and informational**.
      # It is the *source* of the experts and it is not a fallback: the
      # fallback is the engine's own count of the blobs that had to be
      # read from the file, which is the "experts_fallback" component.
      # The component is reported, and it is neither required nor
      # forbidden by the policy: the policy does not name it.
      if fileBacked and arena:
        # **Contradictory** observations. The engine says at once that
        # the experts are in a RAM arena and that they are read from the
        # model file. The predecessor took the mapping and reported it as
        # resident, and the contradiction was silently resolved. It now
        # fails closed: a contradiction is not a residency.
        component.reported = true
        component.state = bsIndeterminate
        component.evidence = "the engine reported both a RAM arena and a file mapping of the experts"
      elif fileBacked:
        component.reported = true
        component.state = bsResident
        component.evidence = "the experts are read from the model file (an allowed mapping, not a fallback)"
      elif arena:
        component.reported = true
        component.state = bsNotResident
        component.evidence = "the experts come from the RAM arena"
      else:
        component.evidence = "the engine reported no file-backed expert tier"
    of "experts_fallback":
      # The **nonresident expert storage fallback**, forbidden by the
      # amended policy.
      #
      # The engine's own counter is the authority: it counts the expert
      # blobs that were read from the file instead of being served from
      # the RAM tier or the GPU cache. A zero is the engine's own
      # statement that nothing fell back to the drive.
      #
      # A **partial** complement residency is never a full residency: a
      # RAM complement that the engine itself describes as falling back
      # to the file ("are read from the file when lent") is a fallback,
      # whatever the size of the complement.
      if fallbackMalformed:
        # A **malformed** counter fails closed. The predecessor fell
        # through to the start-up statement, and the start-up statement
        # was then used as if it were the counter of the invocation that
        # is running now. A malformed counter is now indeterminate, and
        # an indeterminate fallback never authorises anything.
        component.reported = true
        component.state = bsIndeterminate
        component.evidence = "the engine's own fallback counter was reported and could not be read"
      elif fallbackBlobs >= 0 and fallbackBytes >= 0.0:
        component.reported = true
        if fallbackBlobs == 0 and fallbackBytes == 0.0:
          component.state = bsNotResident
          component.evidence = "the engine's own counter: 0 expert blobs read from the file, 0.0 MB read"
        else:
          component.state = bsResident
          component.evidence = "the engine's own counter: " & $fallbackBlobs &
                               " expert blobs read from the file, " & $fallbackBytes & " MB read"
      elif startupFileGib >= 0.0 or startupNoFileReads:
        # The **start-up** statement of the same fact: the file tier is
        # empty and the adaptive swaps read nothing from the file.
        #
        # A **nonzero** file tier at start-up is a fallback: the experts
        # that the RAM did not hold were read from the drive.
        component.reported = true
        if startupFileGib == 0.0 or (startupNoFileReads and startupFileGib < 0.0):
          component.state = bsNotResident
          if startupFileGib >= 0.0:
            component.evidence = "the engine's own start-up statement: the file tier is " &
                                 $startupFileGib & " GiB (0%), and the swaps read no file"
          else:
            component.evidence = "the engine's own start-up statement: the swaps read no file"
        else:
          component.state = bsResident
          component.evidence = "the engine's own start-up statement: the file tier is " &
                               $startupFileGib & " GiB"
      elif fileBackedPartial:
        component.reported = true
        component.state = bsResident
        component.evidence = "the experts that the RAM cannot hold are read from the file"
      elif fallbackReported:
        component.reported = true
        component.state = bsIndeterminate
        component.evidence = "the engine reported a fallback counter that could not be read"
      else:
        # The engine stated no counter at all. The fallback is then **not
        # established**: it is neither absent nor present, and it never
        # authorises anything. The component is reported, because the
        # absence of a counter is an observation and not a silence.
        component.reported = true
        component.state = bsIndeterminate
        component.evidence = "the engine reported no fallback counter"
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

proc residencyFromLog*(path: string, requirements: seq[ResidencyRequirement]): seq[ResidencyComponent] =
  ## The residency of the engine, from the engine's **own** evidence.
  ##
  ## The whole of the log is read, and the **last generation** of it is
  ## the evidence. The observations of the earlier generations are never
  ## combined with it.
  let (present, text) = readFileOptional(path)
  if not present:
    return residencyFromLogText("", requirements)
  residencyFromLogText(text, requirements)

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

proc engineLogPathsFrom*(stdoutText: string): seq[string] =
  ## The paths that the engine's own log has been announced under, in the
  ## order of the announcements.
  ##
  ## The server writes one line into its own standard output at every
  ## start:
  ##
  ##   [server] engine log: /root/.cache/basalt/<model-hash>/engine.log
  ##
  ## That line is written by the invocation that is running now, so the
  ## path it names belongs to that invocation. The engine's own log is
  ## the file that carries its placement statements; the server's standard
  ## output carries none of them.
  ##
  ## The standard output is **appended** to by the unit, and the file is
  ## therefore shared by several invocations. Every announcement is
  ## therefore collected, and the caller picks the one whose log is
  ## actually the log of the invocation that is running now.
  for line in stdoutText.splitLines():
    let trimmed = line.strip()
    let index = trimmed.find("engine log:")
    if index < 0:
      continue
    let rest = trimmed[index + "engine log:".len .. ^1].strip()
    if rest.len > 0:
      result.add rest

proc engineLogPathFrom*(stdoutText: string): string =
  ## The path of the engine's **own** log, as the running invocation
  ## announces it. The **last** announcement wins: it is the one that the
  ## most recent invocation wrote.
  var found = ""
  for path in engineLogPathsFrom(stdoutText):
    found = path
  found

proc residencyComponents*(payload: JsonNode, config: Config, logPath: string,
                          invocationKnown: bool, startedAt: float,
                          logOffset: int64 = -1): seq[ResidencyComponent] =
  ## The residency of the engine: the extraction of its own status
  ## surface, the evidence of its own start-up log, and the merger that
  ## leaves exactly one observation per required component.
  ##
  ## The evidence of the log belongs to the invocation that is running
  ## now: the identity of that invocation must be established, and the
  ## log must not be older than it. The modification time of the file
  ## alone is not the identity of the invocation.
  ##
  ## The **boundary** of the evidence is the log's own content: the
  ## invocation's generation header. A log that carries no header of the
  ## invocation that is running now carries no evidence about it, and the
  ## observations of the earlier generations are never combined with it.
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
      # The **fresh offset** is the boundary: only the bytes that the
      # invocation that is running now wrote are read. A log that is
      # shorter than the offset was replaced rather than appended to, and
      # the whole of it is read instead.
      #
      # A boundary of **-1** means that no boundary was established: the
      # log is **not** read whole, and the evidence of the log is
      # **absent**. The predecessor read the whole of the log and used
      # its last generation, and a log that no invocation of the running
      # one ever wrote was then used as its evidence.
      var text = ""
      if logOffset >= 0:
        let (present, tail) = readFileFrom(logPath, logOffset)
        if present:
          text = tail
      else:
        for requirement in requirements:
          observed.add ResidencyComponent(name: requirement.name, reported: false,
            state: bsIndeterminate, requirement: requirement.requirement,
            evidence: "the invocation-specific boundary of the engine's log was not established")
      proven = residencyFromLogText(text, requirements)
  mergeResidency(observed, proven, requirements)

proc invocationLogOffset*(path: string, startedAt: float): int64 =
  ## The **byte offset** at which the invocation that is running now
  ## began to write into the engine's own log.
  ##
  ## The engine writes one header ("basalt: system: ...") per invocation,
  ## and everything after the **last** header belongs to the invocation
  ## that is running now. The offset of that header is the exact
  ## boundary of the invocation inside the shared, append-only log.
  ##
  ## The boundary is a **content** boundary, and a modification time is
  ## not one: every writer of the shared log shares the time, and it
  ## cannot say where one invocation's writing ended and the next one
  ## began.
  ##
  ## The header carries no moment of its own, so the boundary cannot be
  ## chosen by a time inside it: it is the **last** header of the log,
  ## and the log is bound to the running invocation by the caller, which
  ## refuses a log that was not written by it.
  ##
  ## A log that carries no header at all has no boundary and no
  ## evidence: the observations of an unknown generation are never
  ## combined with the observations of the running one.
  let (present, text) = readFileOptional(path)
  if not present:
    return -1'i64
  var offset = -1'i64
  var position = 0'i64
  var index = 0
  while index < text.len:
    let lineEnd = text.find('\n', index)
    let stop = if lineEnd < 0: text.len else: lineEnd
    let line = text[index ..< stop]
    if line.contains("basalt: system:"):
      # The boundary is the **header itself**: the evidence of the
      # invocation begins with it, because the header is what marks the
      # generation. The offset therefore points **at** the header and not
      # after it, and the reading keeps the mark that identifies the
      # generation.
      offset = position
    if lineEnd < 0:
      break
    position = position + int64(lineEnd - index + 1)
    index = lineEnd + 1
  offset

proc engineLogPathOf*(config: Config): string =
  ## The path of the engine's own log, as it is known **before** the
  ## engine is started.
  ##
  ## The server announces its log path in its own standard output, but
  ## that announcement is written **by the invocation that is starting**,
  ## and it is therefore not available before the start. The path is
  ## nevertheless **deterministic**: the engine writes into a directory
  ## that is named by the digest of the model, and the directory is
  ## created by the engine itself.
  ##
  ## The configured path is the **server's** standard output, and it
  ## carries the announcement of the log. The log of the model is found
  ## under the engine's cache directory, and it is the **only** file that
  ## is called ``engine.log`` there.
  ##
  ## An empty path means that the log is not known before the start, and
  ## the residency evidence is then **absent**: the controller never
  ## falls back to reading the shared log whole.
  if config.engineCacheDir.len == 0:
    return ""
  var found = ""
  try:
    # The walk **descends**: the engine writes its log into a directory
    # that is named by the digest of the model, and that directory is
    # one level **below** the cache directory. A walk that does not
    # descend sees the directory and nothing else, and the log of the
    # model is then never found: the boundary of the invocation is
    # never established, the evidence of the residency is absent, and
    # the readiness can never be satisfied.
    for path in walkDirRec(config.engineCacheDir):
      if lastPathPart(path) != "engine.log" or not fileExists(path):
        # The recursive walk yields the directories as well, and only a
        # **file** can be the log of the engine.
        continue
      if found.len > 0:
        # Two candidates: the log of the invocation is not identified,
        # and the evidence is absent.
        return ""
      found = path
  except OSError:
    return ""
  found

proc preStartLogBoundary*(path: string): int64 =
  ## The **pre-start boundary** of the engine's own log: the size of the
  ## log at the moment **before** the engine was started.
  ##
  ## This is the boundary that the ACT requires. The predecessor
  ## discovered the boundary **afterwards**: it read the shared server
  ## standard output, took the **last** announcement of the log path,
  ## and then took the **last** generation header inside that log. Both
  ## of those are retrospective: a log that the *next* invocation
  ## appends to, and a header that a *later* invocation wrote, would
  ## then be mistaken for the evidence of the invocation that is running
  ## now.
  ##
  ## The boundary is therefore established **before** the start: the
  ## size of the log is recorded, and everything that the invocation
  ## writes is what comes **after** that size. A log that does not
  ## exist yet has a boundary of zero.
  if path.len == 0:
    return -1'i64
  if not fileExists(path):
    return 0'i64
  let size = captureFileSize(path)
  if size < 0:
    return -1'i64
  size

proc residencyEvidence*(payload: JsonNode, config: Config,
                        logPath: string,
                        serverStdout: string = "",
                        boundary: int64 = -1,
                        boundaryPath: string = ""): seq[ResidencyComponent] =
  ## The residency of the engine, bound to the invocation that the
  ## service manager is running now.
  ##
  ## The log that carries the engine's placement statements is the
  ## engine's **own** log, and the running invocation names it in the
  ## server's standard output. The configured path is the server's own
  ## standard output, and it carries none of those statements: it is
  ## therefore only a fallback, and the announcement of the running
  ## invocation is the authority.
  ##
  ## The standard output is shared by several invocations, so the
  ## announcement is bound to the running invocation by the log's own
  ## freshness: only a log that was written after the invocation started
  ## is the log of that invocation. An announcement of an earlier
  ## invocation names a log that is older, and it is refused.
  ##
  ## The **evidence** is then bound to the invocation by the
  ## **invocation-specific boundary** that was established **before** the
  ## start: only the bytes that the running invocation wrote are read,
  ## and the observations of the earlier generations are never combined
  ## with them.
  ##
  ## The predecessor discovered the boundary **afterwards**, by taking
  ## the last historical generation header of the log. That is a
  ## retrospective discovery, and it is refused: when no boundary was
  ## established before the start, the evidence of the log is **absent**.
  let (known, _, started) = unitInvocation(config)
  var effective = logPath
  var candidates = engineLogPathsFrom(serverStdout)
  # The announcements are written in the order of the invocations, so the
  # **last** one is the most recent: it is examined first.
  var index = candidates.len - 1
  while index >= 0:
    let candidate = candidates[index]
    if fileExists(candidate):
      let written = getFileInfo(candidate).lastWriteTime.toUnix.float
      if not known or written + 1.0 >= started:
        effective = candidate
        break
    dec index
  # The **invocation-specific boundary** that was established **before**
  # the start. It is used only when it belongs to the very log that is
  # being read: a boundary of one log is not the boundary of another.
  var offset = -1'i64
  if boundary >= 0 and boundaryPath.len > 0 and boundaryPath == effective:
    offset = boundary
  residencyComponents(payload, config, effective, known, started, offset)

proc unitControlGroup(config: Config, unit: string): string =
  ## The control group of a unit, as the service manager states it.
  ## An empty answer means that the control group is **not established**.
  let answer = systemctl(config, @["show", unit, "-p", "ControlGroup", "--value"])
  if answer.spawnFailed or answer.timedOut or answer.rc != 0:
    return ""
  answer.stdout.strip()

proc processControlGroup(pid: int): string =
  ## The control group of one process, as the kernel states it.
  let (present, text) = readFileOptional("/proc/" & $pid & "/cgroup")
  if not present:
    return ""
  for line in text.splitLines():
    let parts = line.split(':')
    if parts.len >= 3 and parts[0] == "0":
      return parts[2].strip()
  ""

proc controllerIdentityOf*(config: Config): (bool, string, string) =
  ## The identity of the **executing** controller.
  ##
  ## The identity that authorises a mutation is the identity of the
  ## artifact that is **running**, and not the identity of a pathname
  ## that the configuration happens to name. The predecessor hashed the
  ## configured pathname: a controller that was not the qualified
  ## artifact could therefore be launched from any other path, and it
  ## still hashed the qualified artifact and passed the gate.
  ##
  ## On Linux the executing artifact is established through
  ## ``/proc/self/exe``, which the kernel resolves to the very file that
  ## is running. The **installed** artifact is established separately,
  ## through the configured pathname, and the two must be the **same**
  ## artifact: a configured pathname that names another file is a
  ## distribution identity that does not describe the running controller,
  ## and the gate refuses it.
  var executing = ""
  when defined(linux):
    executing = readLinkFile("/proc/self/exe")
  if executing.len == 0:
    # The host does not establish the executing artifact: the identity
    # of the controller is then the identity of the configured
    # pathname, and it is the **only** authority that is left.
    if config.controllerPath.len == 0:
      return (false, "", "the executing controller could not be established")
    executing = config.controllerPath
  if not fileExists(executing):
    return (false, "", "the executing controller " & executing & " is not readable")
  let digest = sha256FileHex(executing)
  if digest.len == 0:
    return (false, "", "the identity of the executing controller could not be established")
  if config.controllerPath.len > 0 and config.controllerPath != executing:
    let installed = sha256FileHex(config.controllerPath)
    if installed.len == 0:
      return (false, "",
              "the installed controller " & config.controllerPath & " is not readable")
    if installed != digest:
      return (false, "",
              "the executing controller " & executing & " is not the installed artifact " &
              config.controllerPath)
  (true, digest, "")

proc newHostBackend*(config: Config): Backend =
  ## The real host: the service manager, the incumbent's own control
  ## program, the card and the engine's own surface.
  new(result)
  # The boundary is **absent** until the engine is started: a controller
  # that never started the engine has no invocation, and the evidence of
  # the log is then absent rather than retrospective.
  result.logBoundary = -1
  result.logBoundaryPath = ""
  # The **backend itself**, captured by the closures below. Inside a
  # closure the name ``result`` belongs to the closure's own return
  # value, and the backend has to be reached by this name.
  let host = result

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

  result.incumbentUnitStart = proc(unit: string): string =
    ## The incumbent is restored by **starting its own unit**. The unit
    ## owns the incumbent's processes, and the unit's control group is
    ## not the control group of the controller: the service manager
    ## kills the control group of the controller's unit when that unit
    ## ends, and the incumbent must not be inside it.
    if unit.len == 0:
      return "the recovery contract names no persistent service for the incumbent"
    let answer = systemctl(config, @["start", unit])
    if answer.spawnFailed:
      return "the service manager could not be started"
    if answer.timedOut:
      return "the incumbent's unit did not start within its budget"
    if answer.rc != 0:
      return "the incumbent's unit did not start: " & answer.stderr.strip()
    ""

  result.incumbentUnitStop = proc(unit: string): string =
    ## The incumbent is stopped by **stopping its own unit**. The unit
    ## stops the incumbent with its own control program, and the
    ## service manager then cleans the control group up.
    if unit.len == 0:
      return "the recovery contract names no persistent service for the incumbent"
    let answer = systemctl(config, @["stop", unit])
    if answer.spawnFailed:
      return "the service manager could not be started"
    if answer.timedOut:
      return "the incumbent's unit did not stop within its budget"
    if answer.rc != 0:
      return "the incumbent's unit did not stop: " & answer.stderr.strip()
    ""

  result.incumbentUnitState = proc(unit: string): EngineUnitState =
    if unit.len == 0:
      return engUnknown
    let answer = systemctl(config, @["is-active", unit])
    if answer.spawnFailed or answer.timedOut:
      return engUnknown
    if answer.rc != 0 and answer.rc != 3 and answer.rc != 4:
      return engUnknown
    parseEngineUnitState(answer.stdout)

  result.incumbentUnitOwns = proc(unit: string, pids: seq[int]): OwnershipResult =
    ## Whether the unit owns the processes. The control group of the
    ## unit must be the control group of every one of the processes:
    ## a process that belongs to the controller's own group is **not**
    ## owned by the unit of the incumbent.
    ##
    ## The three answers are kept apart. A process that belongs to
    ## **another** control group is a **positively external** ownership:
    ## the incumbent runs outside its own unit, and that is established.
    ## A process whose control group could not be read is **unknown**,
    ## and an unknown ownership authorises no mutation.
    if unit.len == 0:
      return OwnershipResult(ownership: ovUnknown,
                              detail: "no unit names the incumbent")
    if pids.len == 0:
      return OwnershipResult(ownership: ovUnknown,
                              detail: "the incumbent's processes are not observed")
    let group = unitControlGroup(config, unit)
    if group.len == 0:
      return OwnershipResult(ownership: ovUnknown,
                              detail: "the control group of the unit " & unit &
                                      " is not established")
    for pid in pids:
      let processGroup = processControlGroup(pid)
      if processGroup.len == 0:
        return OwnershipResult(ownership: ovUnknown,
                                detail: "the control group of the process " & $pid &
                                        " is not established")
      if processGroup != group:
        return OwnershipResult(ownership: ovExternal,
                                detail: "the process " & $pid & " belongs to the control group " &
                                        processGroup & " and not to the control group " & group &
                                        " of the unit " & unit)
    OwnershipResult(ownership: ovOwned, detail: group)

  result.incumbentUnitConfig = proc(unit: string): UnitConfig =
    ## The digest of the **effective** execution configuration of the
    ## unit: the command that the service manager really starts and the
    ## command that it really stops.
    ##
    ## The configuration that is *installed* is not the configuration
    ## that is *effective*: a drop-in file that the service manager
    ## loaded changes the command that the unit really runs. The
    ## restoration may only execute the unit that the verified contract
    ## names, and the effective configuration is the part of the unit
    ## that decides what is executed.
    if unit.len == 0:
      return UnitConfig(known: false, digest: "no unit names the incumbent")
    let answer = systemctl(config, @["show", unit, "-p", "ExecStart", "-p", "ExecStop",
                                     "-p", "FragmentPath", "-p", "DropInPaths"])
    if answer.spawnFailed:
      return UnitConfig(known: false, digest: "the service manager could not be started")
    if answer.timedOut:
      return UnitConfig(known: false,
                         digest: "the effective configuration of the unit did not arrive within its budget")
    if answer.rc != 0:
      return UnitConfig(known: false,
                         digest: "the effective configuration of the unit could not be read: " &
                                 answer.stderr.strip())
    let digest = sha256HexOfText(answer.stdout.strip())
    if digest.len == 0:
      return UnitConfig(known: false,
                         digest: "the effective configuration of the unit could not be digested")
    UnitConfig(known: true, digest: digest)

  result.controllerIdentity = proc(): (bool, string, string) =
    ## The identity of the **executing** controller.
    ##
    ## The identity that authorises a mutation is the identity of the
    ## artifact that is **running**, and not the identity of a pathname
    ## that the configuration happens to name. The predecessor hashed the
    ## configured pathname: a controller that was not the qualified
    ## artifact could therefore be launched from any other path, and it
    ## still hashed the qualified artifact and passed the gate.
    ##
    ## On Linux the executing artifact is established through
    ## ``/proc/self/exe``, which the kernel resolves to the very file that
    ## is running. The **installed** artifact is established separately,
    ## through the configured pathname, and the two must be the **same**
    ## artifact: a configured pathname that names another file is a
    ## distribution identity that does not describe the running
    ## controller, and the gate refuses it.
    var executing = ""
    when defined(linux):
      executing = readLinkFile("/proc/self/exe")
    if executing.len == 0:
      # The host does not establish the executing artifact: the identity
      # of the controller is then the identity of the configured
      # pathname, and it is the **only** authority that is left.
      if config.controllerPath.len == 0:
        return (false, "", "the executing controller could not be established")
      executing = config.controllerPath
    if not fileExists(executing):
      return (false, "", "the executing controller " & executing & " is not readable")
    let digest = sha256FileHex(executing)
    if digest.len == 0:
      return (false, "", "the identity of the executing controller could not be established")
    if config.controllerPath.len > 0 and config.controllerPath != executing:
      let installed = sha256FileHex(config.controllerPath)
      if installed.len == 0:
        return (false, "",
                "the installed controller " & config.controllerPath & " is not readable")
      if installed != digest:
        return (false, "",
                "the executing controller " & executing & " is not the installed artifact " &
                config.controllerPath)
    return (true, digest, "")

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
    # The **invocation-specific boundary** is established **before** the
    # start. The predecessor established it afterwards, by reading the
    # shared server standard output and taking the last announcement of
    # the log path, and then by taking the last generation header inside
    # that log. Both are retrospective: a later invocation would then
    # have its header mistaken for the evidence of this one.
    #
    # The boundary is the size of the log at this moment. Everything
    # that the invocation writes is what comes after it.
    let boundaryPath = engineLogPathOf(config)
    let boundary = preStartLogBoundary(boundaryPath)
    let answer = systemctl(config, @["start", config.engineUnit])
    if answer.spawnFailed:
      return "the service manager could not be started"
    if answer.timedOut:
      return "the engine's unit did not start within its budget"
    if answer.rc != 0:
      return "the engine's unit did not start: " & answer.stderr.strip()
    # The boundary is only **committed** when the start succeeded: a
    # failed start has no invocation, and its boundary would be a
    # boundary of nothing.
    host.logBoundaryPath = boundaryPath
    host.logBoundary = boundary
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
    let (stdoutPresent, stdoutText) = readFileOptional(config.engineLogPath)
    identity.residency.components = residencyEvidence(payload, config,
                                                       config.engineLogPath,
                                                       if stdoutPresent: stdoutText else: "",
                                                       host.logBoundary,
                                                       host.logBoundaryPath)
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
                   "max_tokens": 64,
                   # The model of this release **thinks** before it answers,
                   # and the thinking is charged to the completion. Without
                   # a budget of its own, the whole of a short budget is
                   # spent on the thinking and the answer is empty: the
                   # engine says so itself ("max tokens reached while
                   # thinking, no answer"). The budget of the thinking is
                   # therefore stated, and the answer has room.
                   "reasoning_budget_tokens": 8,
                   "temperature": 0, "stream": false}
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
