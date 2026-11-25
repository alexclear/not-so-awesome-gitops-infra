## The typed model of the lifecycle.
##
## Every observation of the host is a **typed** value. The difference
## between a known absence and an unknown state is part of the type, not a
## convention: an unknown state never authorises a mutation.

import std/[json, strutils, options, sequtils]
import ./util

type
  IncumbentState* = enum
    incRunning          ## the incumbent's own control program says "ready"
    incStopped          ## the incumbent's own control program says "stopped"
    incUnknown          ## the state could not be established

  EngineUnitState* = enum
    engInactive
    engActive
    engFailed
    engUnknown

  PidsObservation* = object
    known*: bool        ## false: the processes could not be discovered
    pids*: seq[int]
    error*: string

  GpuAllocation* = object
    pid*: int
    usedMemoryMib*: int

  GpuLedger* = object
    known*: bool        ## false: the GPU allocations could not be discovered
    allocations*: seq[GpuAllocation]
    error*: string

  ResidencyComponent* = object
    name*: string
    reported*: bool     ## the engine reported this component at all
    resident*: bool     ## and reported it as resident

  ResidencyEvidence* = object
    components*: seq[ResidencyComponent]
    serveLockedBytes*: int64
    servePids*: seq[int]

  EngineIdentity* = object
    observed*: bool     ## the observation itself succeeded
    loaded*: bool
    model*: string
    maxContext*: int
    residency*: ResidencyEvidence
    error*: string

  InferenceOutcome* = object
    ok*: bool
    status*: int
    detail*: string

  ArtifactState* = object
    present*: bool
    verified*: bool
    size*: int64
    sha256*: string
    reason*: string

  RecoveryPhase* = enum
    rpNone
    rpPending             ## the contract is persisted; the incumbent is intact
    rpIncumbentStopped    ## the incumbent is stopped; the obligation is live
    rpEngineStarted       ## the engine is running; the obligation is live
    rpRestoring           ## a restoration is in progress
    rpRestored            ## the incumbent is back; the obligation is resolved
    rpCommitted           ## the activation is committed; the obligation is resolved
    rpFailed              ## the restoration failed; the obligation is unresolved

  RecoveryContract* = object
    profile*: string
    status*: seq[string]
    stop*: seq[string]
    start*: seq[string]

  RecoveryRecord* = object
    operationId*: string
    phase*: RecoveryPhase
    contract*: RecoveryContract
    createdAt*: float
    updatedAt*: float
    attempts*: int
    reason*: string
    lastError*: string

  Config* = object
    stateDir*: string
    engineUnit*: string
    reconcileUnit*: string
    incumbentControl*: string
    incumbentPython*: string
    incumbentProfile*: string
    incumbentProcessMatch*: string
    engineBaseUrl*: string
    engineKeyFile*: string
    engineModel*: string
    engineExpectedContext*: int
    residencyComponents*: seq[string]
    artifactPath*: string
    artifactSha256*: string
    artifactSize*: int64
    stopTimeoutS*: int
    restoreTimeoutS*: int
    loadTimeoutS*: int
    maxRestoreAttempts*: int
    pollS*: int
    commandTimeoutS*: int
    httpTimeoutMs*: int

proc phaseName*(phase: RecoveryPhase): string =
  case phase
  of rpNone: "NONE"
  of rpPending: "PENDING"
  of rpIncumbentStopped: "INCUMBENT_STOPPED"
  of rpEngineStarted: "ENGINE_STARTED"
  of rpRestoring: "RESTORING"
  of rpRestored: "RESTORED"
  of rpCommitted: "COMMITTED"
  of rpFailed: "FAILED"

proc phaseOf*(name: string): RecoveryPhase =
  case name
  of "NONE": rpNone
  of "PENDING": rpPending
  of "INCUMBENT_STOPPED": rpIncumbentStopped
  of "ENGINE_STARTED": rpEngineStarted
  of "RESTORING": rpRestoring
  of "RESTORED": rpRestored
  of "COMMITTED": rpCommitted
  of "FAILED": rpFailed
  else: rpNone

proc isUnresolved*(phase: RecoveryPhase): bool =
  ## An unresolved obligation is one that forbids a new activation. The
  ## obligation survives a failure of the restoration itself.
  phase in [rpPending, rpIncumbentStopped, rpEngineStarted, rpRestoring, rpFailed]

proc contractComplete*(contract: RecoveryContract): bool =
  ## A recovery contract is complete when it names the profile and the
  ## three commands of the incumbent's own control program.
  contract.profile.len > 0 and contract.status.len > 0 and
    contract.stop.len > 0 and contract.start.len > 0

# --- the configuration -------------------------------------------------------

proc nodeOf(node: JsonNode, key: string): JsonNode =
  if node.kind == JObject and node.hasKey(key):
    node[key]
  else:
    nil

proc stringOf(node: JsonNode, key: string, fallback: string): string =
  let child = nodeOf(node, key)
  if child.kind == JString: child.getStr else: fallback

proc intOf(node: JsonNode, key: string, fallback: int): int =
  let child = nodeOf(node, key)
  if child.kind == JInt: child.getInt
  elif child.kind == JFloat: int(child.getFloat)
  elif child.kind == JString:
    try: parseInt(child.getStr)
    except ValueError: fallback
  else: fallback

proc int64Of(node: JsonNode, key: string, fallback: int64): int64 =
  let child = nodeOf(node, key)
  if child.kind == JInt: int64(child.getInt)
  elif child.kind == JFloat: int64(child.getFloat)
  else: fallback

proc stringListOf(node: JsonNode, key: string): seq[string] =
  let child = nodeOf(node, key)
  if child.kind == JArray:
    for item in child:
      if item.kind == JString:
        result.add item.getStr

proc parseConfig*(path: string): Config =
  ## Read the rendered configuration of the controller.
  let (present, text) = readFileIfExists(path)
  if not present:
    raise newException(IOError, "the configuration " & path & " is not readable")
  let node = parseJson(text)
  if node.kind != JObject:
    raise newException(ValueError, "the configuration " & path & " is not an object")
  result.stateDir = stringOf(node, "state_dir", "/opt/basalt/state")
  result.engineUnit = stringOf(node, "engine_unit", "basalt")
  result.reconcileUnit = stringOf(node, "reconcile_unit", "basalt-reconcile")
  let incumbent = nodeOf(node, "incumbent")
  result.incumbentControl = stringOf(incumbent, "control", "")
  result.incumbentPython = stringOf(incumbent, "python", "")
  result.incumbentProfile = stringOf(incumbent, "profile", "")
  result.incumbentProcessMatch = stringOf(incumbent, "process_match", "strata --serve")
  let engine = nodeOf(node, "engine")
  result.engineBaseUrl = stringOf(engine, "base_url", "http://127.0.0.1:18081")
  result.engineKeyFile = stringOf(engine, "key_file", "")
  result.engineModel = stringOf(engine, "model", "")
  result.engineExpectedContext = intOf(engine, "expected_context", 0)
  result.residencyComponents = stringListOf(engine, "residency_components")
  if result.residencyComponents.len == 0:
    result.residencyComponents = @["experts", "ple"]
  let artifact = nodeOf(node, "artifact")
  result.artifactPath = stringOf(artifact, "path", "")
  result.artifactSha256 = stringOf(artifact, "sha256", "").toLowerAscii
  result.artifactSize = int64Of(artifact, "size", 0)
  let budgets = nodeOf(node, "budgets")
  result.stopTimeoutS = intOf(budgets, "stop_timeout_s", 120)
  result.restoreTimeoutS = intOf(budgets, "restore_timeout_s", 3600)
  result.loadTimeoutS = intOf(budgets, "load_timeout_s", 4200)
  result.maxRestoreAttempts = intOf(budgets, "max_restore_attempts", 3)
  result.pollS = intOf(budgets, "poll_s", 5)
  result.commandTimeoutS = intOf(budgets, "command_timeout_s", 120)
  result.httpTimeoutMs = intOf(budgets, "http_timeout_ms", 30000)

# --- the recovery record -----------------------------------------------------

proc contractToJson(contract: RecoveryContract): JsonNode =
  result = newJObject()
  result["profile"] = %contract.profile
  result["status"] = %contract.status
  result["stop"] = %contract.stop
  result["start"] = %contract.start

proc contractOfJson(node: JsonNode): RecoveryContract =
  result.profile = stringOf(node, "profile", "")
  result.status = stringListOf(node, "status")
  result.stop = stringListOf(node, "stop")
  result.start = stringListOf(node, "start")

proc recordToJson*(record: RecoveryRecord): JsonNode =
  result = newJObject()
  result["schema"] = %1
  result["operation_id"] = %record.operationId
  result["phase"] = %phaseName(record.phase)
  result["contract"] = contractToJson(record.contract)
  result["created_at"] = %record.createdAt
  result["updated_at"] = %record.updatedAt
  result["attempts"] = %record.attempts
  result["reason"] = %record.reason
  result["last_error"] = %record.lastError

proc recordOfJson*(node: JsonNode): RecoveryRecord =
  result.operationId = stringOf(node, "operation_id", "")
  result.phase = phaseOf(stringOf(node, "phase", "NONE"))
  result.contract = contractOfJson(nodeOf(node, "contract"))
  result.createdAt = float(int64Of(node, "created_at", 0))
  result.updatedAt = float(int64Of(node, "updated_at", 0))
  result.attempts = intOf(node, "attempts", 0)
  result.reason = stringOf(node, "reason", "")
  result.lastError = stringOf(node, "last_error", "")
