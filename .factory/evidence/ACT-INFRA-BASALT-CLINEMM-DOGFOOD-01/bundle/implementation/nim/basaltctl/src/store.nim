## The durable state of the lifecycle: one recovery record, one journal and
## one exclusive ownership mechanism.
##
## The recovery record is the **single** durable obligation of an
## activation. It is written before the incumbent is interrupted, it is
## synchronised with its directory, and it survives the death of the
## process that wrote it.

import std/[json, os, posix, oserrors]
import ./model
import ./util
import ./sha256

const
  F_LOCK = 1.cint
  F_TLOCK = 2.cint
  F_ULOCK = 3.cint

type
  Store* = ref object
    stateDir*: string
    recordPath*: string
    journalPath*: string
    lockPath*: string
    lockFd*: int

proc newStore*(stateDir: string): Store =
  new(result)
  result.stateDir = stateDir
  result.recordPath = stateDir / "recovery.json"
  result.journalPath = stateDir / "lifecycle.jsonl"
  result.lockPath = stateDir / "lifecycle.lock"
  result.lockFd = -1
  ensureDirectory(stateDir)

proc operationId*(): string =
  ## A random identity of one lifecycle operation.
  ##
  ## The identity is **printable hexadecimal**. The predecessor put the
  ## raw bytes of the random source into the record, and an identity is
  ## therefore not printable, not greppable, and not safely transportable
  ## through a journal, a log line or a command line. The digest of the
  ## random bytes is the identity now: it is lowercase hexadecimal, it
  ## is fixed-width, and it carries the whole of the entropy.
  ##
  ## The **existing** records are not rewritten: their identity is
  ## carried as it is, and it is accepted as a legacy identity. The
  ## compatibility is checked in :func:`operationIdAcceptable`.
  var bytes = newSeq[byte](16)
  let handle = open("/dev/urandom", fmRead)
  try:
    discard handle.readBuffer(addr bytes[0], bytes.len)
  finally:
    handle.close()
  sha256Hex(bytes)

proc acquireLock*(store: Store): bool =
  ## Take the exclusive ownership of the lifecycle. The lock is an
  ## advisory whole-file lock: the kernel releases it when the process
  ## dies, so an interrupted operation never leaves a stale lock behind.
  if store.lockFd >= 0:
    return true
  let fd = posix.open(store.lockPath.cstring, posix.O_RDWR or posix.O_CREAT, 0o600)
  if fd < 0:
    return false
  if posix.lockf(fd, F_TLOCK, 0) != 0:
    discard posix.close(fd)
    return false
  store.lockFd = fd
  true

proc acquireLockWithin*(store: Store, waitSeconds: int): bool =
  ## Take the exclusive ownership of the lifecycle, waiting for it.
  ##
  ## The reconciliation is triggered by the service manager **while** the
  ## activation may still hold the lock: an operation that gives up at
  ## once would leave the recovery obligation unexecuted. The wait is
  ## bounded, and it reports the contention when it expires.
  if waitSeconds <= 0:
    return store.acquireLock()
  let deadline = monotonicSeconds() + float(waitSeconds)
  while true:
    if store.acquireLock():
      return true
    if monotonicSeconds() >= deadline:
      return false
    sleepMilliseconds(200)

proc releaseLock*(store: Store) =
  if store.lockFd >= 0:
    discard posix.lockf(cint(store.lockFd), F_ULOCK.cint, 0)
    discard posix.close(cint(store.lockFd))
    store.lockFd = -1

proc readRecordStrict(path: string): (bool, string) =
  ## Read the recovery record.
  ##
  ## Only a **genuine ENOENT** establishes the absence of the record. An
  ## existing file that cannot be read, and an object at the path that is
  ## not a regular file, are errors: they are not the absence of an
  ## obligation, and they must never authorise an operation.
  let fd = posix.open(path.cstring, posix.O_RDONLY)
  if fd < 0:
    let code = osLastError()
    if code == OSErrorCode(int32(posix.ENOENT)):
      return (false, "")
    raise newException(IOError,
      "the recovery record " & path & " could not be opened: " & osErrorMsg(code))
  try:
    var info: posix.Stat
    if posix.fstat(fd, info) != 0:
      raise newException(IOError,
        "the recovery record " & path & " could not be inspected")
    if (int32(info.st_mode) and int32(posix.S_IFMT)) != int32(posix.S_IFREG):
      raise newException(IOError,
        "the recovery record " & path & " is not a regular file")
    var content = ""
    var buffer: array[4096, byte]
    while true:
      let count = posix.read(fd, addr buffer[0], buffer.len)
      if count < 0:
        raise newException(IOError,
          "the recovery record " & path & " could not be read")
      if count == 0:
        break
      var index = 0
      while index < count:
        content.add char(buffer[index])
        index += 1
    (true, content)
  finally:
    discard posix.close(fd)

proc loadRecord*(store: Store): RecoveryRecord =
  ## Read the recovery record.
  ##
  ## Only a **positively established absence** is a record without an
  ## obligation. A record that exists but cannot be read, that is not a
  ## JSON document, that carries an unknown phase, that misses a
  ## mandatory field or that carries a contract whose digest does not
  ## match its content is an error: it may hide an obligation that nobody
  ## may ignore, and it must never authorise a new operation.
  ##
  ## The record is read as **bytes**, and the JSON is parsed with a
  ## lenient UTF-8 decoding. The predecessor stored the identity of the
  ## contract and the identity of the operation as the **raw bytes** of
  ## their digests, and the durable record was therefore not valid
  ## UTF-8: the strict parser refused the whole record, and the
  ## controller could not read its own obligation at all. The lenient
  ## decoding keeps the legacy record readable, and the legacy identity
  ## is still verified against the legacy digest.
  let (present, text) = readRecordStrict(store.recordPath)
  if not present:
    return RecoveryRecord(phase: rpNone)
  var node: JsonNode
  try:
    node = parseJson(text)
  except JsonParsingError as error:
    # The record may be the **legacy** one, whose identities are raw
    # bytes. The lenient decoding replaces every invalid byte with the
    # Unicode replacement character, and the legacy identity is then
    # matched by its **escaped** form.
    var recovered = false
    try:
      node = parseJson(decodeUtf8Lenient(text))
      recovered = true
    except JsonParsingError:
      discard recovered
    if not recovered:
      raise newException(ValueError,
        "the recovery record " & store.recordPath & " is malformed: " & error.msg)
  try:
    return recordOfJson(node)
  except ValueError as error:
    raise newException(ValueError,
      "the recovery record " & store.recordPath & " is invalid: " & error.msg)

proc saveRecord*(store: Store, record: RecoveryRecord) =
  ## Persist the recovery record. The write is durable: the file is
  ## synchronised, it is renamed into place, and its directory is
  ## synchronised too.
  let node = recordToJson(record)
  writeFileDurable(store.recordPath, node.pretty(2) & "\n")

proc appendJournal*(store: Store, event: JsonNode) =
  ## The journal is an append-only account of what the controller did.
  ## Its synchronisation is checked like the record's: an unsynchronised
  ## journal is a failed journal.
  var handle = open(store.journalPath, fmAppend)
  try:
    handle.write(event.pretty(2) & "\n")
    handle.flushFile()
    if posix.fsync(cint(getFileHandle(handle))) != 0:
      raise newException(IOError,
        "the journal " & store.journalPath & " could not be synchronised")
  finally:
    handle.close()

proc journalEvent*(state: string, detail: JsonNode = nil): JsonNode =
  result = newJObject()
  result["at"] = %wallClockSeconds()
  result["state"] = %state
  if detail != nil:
    result["detail"] = detail
