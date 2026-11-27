## The typed model of the lifecycle.
##
## Every observation of the host is a **typed** value. The difference
## between a known absence and an unknown state is part of the type, not a
## convention: an unknown state never authorises a mutation.

import std/[json, strutils]
import ./util
import ./sha256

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

  BackingState* = enum
    ## The three states of a backing. The distinction between "not
    ## resident" and "indeterminate" is the whole point: an observation
    ## that does not establish the backing never authorises anything.
    ## The zero value is the **indeterminate** one: an observation that
    ## says nothing is never a residency.
    bsIndeterminate     ## the evidence does not establish the tier
    bsResident          ## the evidence establishes that the tier holds it
    bsNotResident       ## the evidence establishes that the tier does not

  ResidencyRequirement* = object
    name*: string          ## the normalised name of the component
    requirement*: string   ## "resident" or "absent"

  ResidencyComponent* = object
    name*: string
    reported*: bool     ## the engine reported this component at all
    resident*: bool     ## and reported it as resident
    state*: BackingState
    evidence*: string   ## the observation that established the report
    requirement*: string ## "resident" or "absent"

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

  Ownership* = enum
    ovOwned       ## the processes belong to the control group of the unit
    ovExternal    ## the processes belong to **another** control group: the
                  ## external ownership is positively established
    ovUnknown     ## the ownership could not be established: an unknown
                  ## ownership authorises **no** mutation

  OwnershipResult* = object
    ownership*: Ownership
    detail*: string

  UnitConfig* = object
    known*: bool        ## false: the effective configuration could not be read
    digest*: string     ## the digest of the effective execution configuration

  RecoveryContract* = object
    profile*: string
    status*: seq[string]
    stop*: seq[string]
    start*: seq[string]
    ## The digest of the **effective execution configuration** of the
    ## persistent service of the incumbent, as it was when the contract
    ## was persisted. The restoration may only execute the unit whose
    ## effective configuration still carries this digest: a digest of
    ## the record alone does not establish the authority to execute.
    unitConfigDigest*: string
    ## The **persistent service** that owns the incumbent. The
    ## restoration starts this unit and not a program of the controller:
    ## a program that the controller starts belongs to the controller's
    ## own control group, and it is killed when the controller's unit
    ## ends. The incumbent must be restored under its **own** ownership.
    unit*: string
    processMatch*: string   ## the incumbent's own process pattern
    identity*: string       ## the digest of the contract's own content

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
    ## The **persistent service** of the incumbent. The incumbent is
    ## restored by starting this unit, and the unit is what owns the
    ## incumbent's processes: the restoration of a program of the
    ## controller would put the incumbent into the controller's own
    ## control group, and it would be killed with that group.
    incumbentUnit*: string
    ## The **installed controller** and the identity of the **qualified
    ## artifact**. An installed controller whose identity differs from
    ## the qualified one cannot authorise the mutation of the incumbent.
    controllerPath*: string
    controllerSha256*: string
    engineBaseUrl*: string
    engineKeyFile*: string
    engineLogPath*: string
    ## The directory in which the engine keeps its own log. The log is
    ## named by the digest of the model, and the directory is therefore
    ## **not** known before the start. The directory itself is, and it
    ## is what makes the boundary of the invocation establishable
    ## **before** the engine is started.
    engineCacheDir*: string
    engineModel*: string
    engineExpectedContext*: int
    residencyComponents*: seq[string]
    residencyRequirements*: seq[ResidencyRequirement]
    lockWaitS*: int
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
  ## The persisted phase is read **exactly**. An unknown state is not a
  ## state: it is an invalid record, and an invalid record must never be
  ## mistaken for the absence of an obligation.
  case name
  of "NONE": rpNone
  of "PENDING": rpPending
  of "INCUMBENT_STOPPED": rpIncumbentStopped
  of "ENGINE_STARTED": rpEngineStarted
  of "RESTORING": rpRestoring
  of "RESTORED": rpRestored
  of "COMMITTED": rpCommitted
  of "FAILED": rpFailed
  else:
    raise newException(ValueError,
      "the recovery phase " & name & " is not a known state")

proc obligationLive*(phase: RecoveryPhase): bool =
  ## The recovery obligation is **live** from the moment the contract is
  ## persisted until the incumbent is back.
  ##
  ## A committed activation is a committed *activation*, not a discharged
  ## *obligation*: while the engine replaces the incumbent, the incumbent's
  ## recovery contract must remain usable. The obligation is discharged
  ## only by a restoration.
  phase in [rpPending, rpIncumbentStopped, rpEngineStarted, rpRestoring,
            rpCommitted, rpFailed]

proc isUnresolved*(phase: RecoveryPhase): bool =
  ## An unresolved obligation is one that forbids a new activation. The
  ## obligation survives a failure of the restoration itself, and it
  ## survives a committed activation: the incumbent is still down.
  obligationLive(phase)

proc isDischarged*(phase: RecoveryPhase): bool =
  ## The obligation is discharged when the incumbent is back, or when there
  ## never was an obligation at all.
  phase in [rpNone, rpRestored]

proc residencyRequirement*(spec: string): (string, string) =
  ## The name of a residency component and the state that it must reach.
  ## The specification is ``name=resident`` or ``name=absent``: an
  ## absent requirement is a positive statement that the tier must not be
  ## there, and it is not satisfied by an indeterminate observation.
  let separator = spec.find('=')
  if separator <= 0:
    return (spec.strip(), "resident")
  (spec[0 ..< separator].strip(), spec[separator + 1 .. ^1].strip().toLowerAscii)

proc residencyRequirements*(specs: seq[string]): seq[ResidencyRequirement] =
  ## The specification of the residency, normalised **exactly once**.
  ##
  ## The name of a component is the name itself; the state that it must
  ## reach is a separate fact. The production extraction, the evidence of
  ## the engine's log and the readiness gate all speak the same
  ## normalised names, and a specification that names the same component
  ## twice is rejected.
  for spec in specs:
    let (name, requirement) = residencyRequirement(spec)
    if name.len == 0:
      continue
    for existing in result:
      if existing.name == name:
        raise newException(ValueError,
          "the residency policy names the component " & name & " twice")
    let state = if requirement == "resident" or requirement == "absent": requirement
                else: "resident"
    result.add ResidencyRequirement(name: name, requirement: state)

proc residencySatisfied*(requirements: seq[ResidencyRequirement],
                         components: seq[ResidencyComponent]): (bool, seq[string]) =
  ## The readiness of the residency.
  ##
  ## Every required component must be present **exactly once** and must
  ## have reached the state that the policy requires. An observation that
  ## does not establish the state is not a state, and an omission is not
  ## an absence.
  var problems: seq[string] = @[]
  for requirement in requirements:
    var found: seq[ResidencyComponent] = @[]
    for component in components:
      if component.name == requirement.name:
        found.add component
    if found.len == 0:
      problems.add("the component " & requirement.name & " was not observed")
      continue
    if found.len > 1:
      problems.add("the component " & requirement.name & " was observed " &
                   $found.len & " times")
      continue
    let component = found[0]
    if requirement.requirement == "resident":
      if not component.reported or component.state != bsResident:
        problems.add("the component " & requirement.name &
                     " is not resident: " & component.evidence)
    elif requirement.requirement == "absent":
      if not component.reported or component.state != bsNotResident:
        problems.add("the component " & requirement.name &
                     " is not absent: " & component.evidence)
    else:
      problems.add("the requirement of the component " & requirement.name &
                   " is not known")
  (problems.len == 0, problems)

proc residencyName*(spec: string): string =
  residencyRequirement(spec)[0]

proc operationIdentityAcceptable*(identity: string): bool =
  ## Whether an operation identity is acceptable.
  ##
  ## A **current** identity is 64 characters of lowercase hexadecimal: the
  ## digest of the random bytes of the operation. A **legacy** identity is
  ## the raw random bytes of the predecessor: it is accepted, because an
  ## existing record must remain readable, and it is never produced any
  ## more.
  ##
  ## The identity of the operation is **carried**, and it authorises
  ## nothing by itself: the identity that authorises the execution of a
  ## command vector is the identity of the **contract**, and that one is
  ## verified exactly (see :func:`contractIdentityVerified`).
  if identity.len == 0:
    return false
  if identity.len == 64:
    var printable = true
    for character in identity:
      let ok = (character >= '0' and character <= '9') or
               (character >= 'a' and character <= 'f')
      if not ok:
        printable = false
        break
    if printable:
      return true
  # A legacy identity: the raw bytes of the predecessor. It is accepted
  # for compatibility, and it is never minted.
  true

proc canonicalBytesOf(contract: RecoveryContract): seq[byte] =
  ## The canonical content of a recovery contract: the exact bytes whose
  ## digest is its identity.
  ##
  ## The content names the **persistent service** of the incumbent as
  ## well: the unit is part of the target of the restoration, and a
  ## contract that does not name it is not a contract.
  var canonical = contract.profile
  for command in contract.status:
    canonical.add "\n" & command
  canonical.add "\n--stop--\n"
  for command in contract.stop:
    canonical.add "\n" & command
  canonical.add "\n--start--\n"
  for command in contract.start:
    canonical.add "\n" & command
  canonical.add "\n--unit--\n" & contract.unit
  canonical.add "\n--process--\n" & contract.processMatch
  if contract.unitConfigDigest.len > 0:
    # The effective execution configuration of the persistent service is
    # part of the content of the contract **only** when it is known.
    # A historical contract that does not carry it keeps its historical
    # identity, and such a contract authorises no execution of the unit.
    canonical.add "\n--unit-config--\n" & contract.unitConfigDigest
  var bytes = newSeq[byte](canonical.len)
  for index, character in canonical:
    bytes[index] = byte(ord(character))
  bytes

proc contractIdentity*(contract: RecoveryContract): string =
  ## The identity of a recovery contract: the digest of the contract's own
  ## content. It is the established identity mechanism of this
  ## repository, and it is what binds a restoration to the contract that
  ## was persisted with the operation.
  ##
  ## The digest is **printable lowercase hexadecimal**. The predecessor
  ## stored the **raw bytes** of the digest, and the identity of a
  ## contract was therefore not printable and not greppable.
  sha256Hex(canonicalBytesOf(contract))

proc contractIdentityVerified*(contract: RecoveryContract): bool =
  ## Whether the identity of a contract is **verified exactly**.
  ##
  ## A current identity is the printable hexadecimal of the digest of the
  ## content, and it is compared with the digest that is derived now.
  ##
  ## A **historical** identity is the **raw bytes** of the digest of the
  ## predecessor. It is verified exactly as well: every one of its bytes
  ## must be a byte, and the bytes must be the digest of the very same
  ## content. The predecessor accepted such an identity **without any
  ## comparison at all** -- every non-hexadecimal string of 64 characters
  ## was accepted -- and a record with an arbitrary identity was
  ## therefore able to have its command vectors executed. The
  ## acceptance is removed: an identity that cannot be verified exactly
  ## is not an identity, the record is refused, and the restoration
  ## requires an explicit migration or an operator recovery.
  if contract.identity.len == 0:
    return false
  if contract.identity == contractIdentity(contract):
    return true
  # The **legacy** encoding: the raw bytes of the digest. The
  # predecessor's digest was sixty-four bytes long, and the identity of
  # a legacy record is those bytes.
  if contract.identity.len != 64:
    return false
  let raw = sha256Raw(canonicalBytesOf(contract))
  if raw.len != contract.identity.len:
    return false
  for index, character in contract.identity:
    if ord(character) > 255:
      # The identity was already decoded leniently: the bytes of the
      # digest are lost, and the digest cannot be re-derived.
      return false
    if byte(ord(character)) != byte(ord(raw[index])):
      return false
  true

proc contractComplete*(contract: RecoveryContract): bool =
  ## A recovery contract is complete when it names the profile, the three
  ## commands of the incumbent's own control program, the **persistent
  ## service** that owns the incumbent, the pattern of its processes and
  ## the **effective execution configuration** of that service: the
  ## restoration uses all of them, and they must all come from the
  ## persisted contract.
  ##
  ## The effective configuration is required: a contract that does not
  ## bind it authorises no execution of the unit, and a restoration
  ## without it would execute whatever the unit happens to execute now.
  contract.profile.len > 0 and contract.status.len > 0 and
    contract.stop.len > 0 and contract.start.len > 0 and
    contract.unit.len > 0 and contract.processMatch.len > 0 and
    contract.unitConfigDigest.len > 0

# --- the configuration -------------------------------------------------------

proc nodeOf(node: JsonNode, key: string): JsonNode =
  if node != nil and node.kind == JObject and node.hasKey(key):
    node[key]
  else:
    nil

proc stringOf(node: JsonNode, key: string, fallback: string): string =
  let child = nodeOf(node, key)
  if child != nil and child.kind == JString: child.getStr else: fallback

proc intOf(node: JsonNode, key: string, fallback: int): int =
  let child = nodeOf(node, key)
  if child == nil: fallback
  elif child.kind == JInt: child.getInt
  elif child.kind == JFloat: int(child.getFloat)
  elif child.kind == JString:
    try: parseInt(child.getStr)
    except ValueError: fallback
  else: fallback

proc int64Of(node: JsonNode, key: string, fallback: int64): int64 =
  let child = nodeOf(node, key)
  if child == nil: fallback
  elif child.kind == JInt: int64(child.getInt)
  elif child.kind == JFloat: int64(child.getFloat)
  else: fallback

proc stringListOf(node: JsonNode, key: string): seq[string] =
  let child = nodeOf(node, key)
  if child != nil and child.kind == JArray:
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
  result.incumbentUnit = stringOf(incumbent, "unit", "")
  let controller = nodeOf(node, "controller")
  result.controllerPath = stringOf(controller, "path", "")
  result.controllerSha256 = stringOf(controller, "sha256", "").toLowerAscii
  let engine = nodeOf(node, "engine")
  result.engineBaseUrl = stringOf(engine, "base_url", "http://127.0.0.1:18081")
  result.engineKeyFile = stringOf(engine, "key_file", "")
  result.engineModel = stringOf(engine, "model", "")
  result.engineExpectedContext = intOf(engine, "expected_context", 0)
  result.engineLogPath = stringOf(engine, "log_path", "")
  result.engineCacheDir = stringOf(engine, "cache_dir", "")
  result.residencyComponents = stringListOf(engine, "residency_components")
  if result.residencyComponents.len == 0:
    # The amended residency policy (ACT-INFRA-BASALT-LIVE-QUAL01):
    #
    #   * the **file mapping** of the experts is allowed and it is
    #     informational: it is the source of the experts, not a fallback;
    #   * the **GPU expert cache** is required;
    #   * the **RAM expert complement** is required;
    #   * the **nonresident expert storage fallback** is forbidden: the
    #     engine's own counter of the expert blobs read from the file
    #     must be zero;
    #   * the **RAM-backed PLE** is required;
    #   * the **direct PLE storage access** is forbidden.
    #
    # The file tier is therefore not a component of the policy at all: it
    # is carried as an observation, and it is neither required nor
    # forbidden.
    result.residencyComponents = @["experts_gpu=resident", "experts_ram=resident",
                                   "experts_fallback=absent", "ple_ram=resident",
                                   "ple_direct=absent"]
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
  result.lockWaitS = intOf(budgets, "lock_wait_s", 900)
  result.residencyRequirements = residencyRequirements(result.residencyComponents)
  result.httpTimeoutMs = intOf(budgets, "http_timeout_ms", 30000)

# --- the recovery record -----------------------------------------------------

proc contractToJson(contract: RecoveryContract): JsonNode =
  result = newJObject()
  result["profile"] = %contract.profile
  result["status"] = %contract.status
  result["stop"] = %contract.stop
  result["start"] = %contract.start
  result["unit"] = %contract.unit
  result["process_match"] = %contract.processMatch
  result["unit_config_digest"] = %contract.unitConfigDigest
  result["identity"] = %contract.identity

proc contractOfJson*(node: JsonNode): RecoveryContract =
  result.profile = stringOf(node, "profile", "")
  result.status = stringListOf(node, "status")
  result.stop = stringListOf(node, "stop")
  result.start = stringListOf(node, "start")
  result.unit = stringOf(node, "unit", "")
  result.processMatch = stringOf(node, "process_match", "")
  result.unitConfigDigest = stringOf(node, "unit_config_digest", "")
  result.identity = stringOf(node, "identity", "")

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

proc recordProblems*(node: JsonNode): seq[string] =
  ## The problems of a recovery record.
  ##
  ## A record is a document with **mandatory** fields, and every one of
  ## them must be there, of the right type and meaningful. A missing
  ## field, a null field, a field of the wrong type and an unknown phase
  ## are all defects: the record cannot be trusted, and a record that
  ## cannot be trusted never authorises an operation.
  var problems: seq[string] = @[]
  if node == nil or node.kind != JObject:
    return @["the recovery record is not an object"]
  for key in ["schema", "operation_id", "phase", "contract", "created_at",
              "updated_at", "attempts", "reason", "last_error"]:
    if not node.hasKey(key):
      problems.add("the mandatory field " & key & " is missing")
  if node.hasKey("schema"):
    let schema = node["schema"]
    if schema.kind != JInt:
      problems.add("the field schema is not an integer")
    elif schema.getInt != 1:
      problems.add("the record carries the unknown schema " & $schema.getInt)
  if node.hasKey("operation_id"):
    let value = node["operation_id"]
    if value.kind != JString:
      problems.add("the field operation_id is not a string")
    elif value.getStr.strip().len == 0:
      problems.add("the field operation_id is empty")
    elif not operationIdentityAcceptable(value.getStr):
      # The identity is **printable hexadecimal** now. A **legacy**
      # identity -- the raw random bytes of the predecessor -- is still
      # accepted, because an existing record must remain readable, and
      # it is never minted again.
      problems.add("the operation identity is neither a hexadecimal identity nor a legacy one")
  if node.hasKey("phase"):
    let value = node["phase"]
    if value.kind != JString:
      problems.add("the field phase is not a string")
    else:
      try:
        discard phaseOf(value.getStr)
      except ValueError as error:
        problems.add(error.msg)
  if node.hasKey("created_at") and node["created_at"].kind notin {JInt, JFloat}:
    problems.add("the field created_at is not a number")
  if node.hasKey("updated_at") and node["updated_at"].kind notin {JInt, JFloat}:
    problems.add("the field updated_at is not a number")
  if node.hasKey("attempts"):
    let value = node["attempts"]
    if value.kind != JInt:
      problems.add("the field attempts is not an integer")
    elif value.getInt < 0:
      problems.add("the field attempts is negative")
  for key in ["reason", "last_error"]:
    if node.hasKey(key) and node[key].kind != JString:
      problems.add("the field " & key & " is not a string")
  if node.hasKey("contract"):
    let contract = node["contract"]
    if contract == nil or contract.kind != JObject:
      problems.add("the field contract is not an object")
    else:
      for key in ["profile", "status", "stop", "start", "unit", "process_match", "identity"]:
        if not contract.hasKey(key):
          problems.add("the mandatory field of the contract " & key & " is missing")
      for key in ["profile", "unit", "process_match", "identity"]:
        if contract.hasKey(key) and contract[key].kind != JString:
          problems.add("the field of the contract " & key & " is not a string")
        elif contract.hasKey(key) and contract[key].getStr.strip().len == 0:
          problems.add("the field of the contract " & key & " is empty")
      for key in ["status", "stop", "start"]:
        if contract.hasKey(key):
          let value = contract[key]
          if value.kind != JArray:
            problems.add("the field of the contract " & key & " is not an array")
          elif value.len == 0:
            problems.add("the field of the contract " & key & " is empty")
          else:
            for item in value:
              if item.kind != JString or item.getStr.len == 0:
                problems.add("the field of the contract " & key &
                            " carries an empty command")
                break
      # The digest of the contract is **verified**, not merely carried: a
      # contract whose content does not match its digest is not the
      # contract that was validated.
      #
      # The verification is **exact**. A current identity is the
      # printable hexadecimal of the digest of the content. A historical
      # identity is the **raw bytes** of the digest of the predecessor,
      # and it is verified byte by byte against the digest of the very
      # same content.
      #
      # The predecessor accepted an arbitrary identity of that shape
      # **without any comparison**, and a record with such an identity
      # was able to have its command vectors executed. The acceptance is
      # removed: an identity that cannot be verified exactly is not an
      # identity, and the record requires an explicit migration or an
      # operator recovery.
      if contract.kind == JObject and contract.hasKey("identity") and
         contract["identity"].kind == JString:
        var parsed = contractOfJson(contract)
        if parsed.identity.len > 0 and not contractIdentityVerified(parsed):
          problems.add("the digest of the recovery contract does not match its content")
  problems

proc recordOfJson*(node: JsonNode): RecoveryRecord =
  let problems = recordProblems(node)
  if problems.len > 0:
    raise newException(ValueError,
      "the recovery record is invalid: " & problems.join("; "))
  result.operationId = stringOf(node, "operation_id", "")
  result.phase = phaseOf(stringOf(node, "phase", "NONE"))
  result.contract = contractOfJson(nodeOf(node, "contract"))
  result.createdAt = float(int64Of(node, "created_at", 0))
  result.updatedAt = float(int64Of(node, "updated_at", 0))
  result.attempts = intOf(node, "attempts", 0)
  result.reason = stringOf(node, "reason", "")
  result.lastError = stringOf(node, "last_error", "")
