## The durable state of the lifecycle: one recovery record, one journal and
## one exclusive ownership mechanism.
##
## The recovery record is the **single** durable obligation of an
## activation. It is written before the incumbent is interrupted, it is
## synchronised with its directory, and it survives the death of the
## process that wrote it.

import std/[json, os, posix, strutils]
import ./model
import ./util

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
  var bytes = newString(16)
  let handle = open("/dev/urandom", fmRead)
  try:
    discard handle.readBuffer(addr bytes[0], bytes.len)
  finally:
    handle.close()
  bytes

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

proc releaseLock*(store: Store) =
  if store.lockFd >= 0:
    discard posix.lockf(cint(store.lockFd), F_ULOCK.cint, 0)
    discard posix.close(cint(store.lockFd))
    store.lockFd = -1

proc loadRecord*(store: Store): RecoveryRecord =
  ## Read the recovery record. A missing record is a known absence and not
  ## an error; a malformed record is an error, because it may hide an
  ## obligation that nobody may ignore.
  let (present, text) = readFileIfExists(store.recordPath)
  if not present:
    return RecoveryRecord(phase: rpNone)
  try:
    let node = parseJson(text)
    return recordOfJson(node)
  except JsonParsingError as error:
    raise newException(ValueError,
      "the recovery record " & store.recordPath & " is malformed: " & error.msg)

proc saveRecord*(store: Store, record: RecoveryRecord) =
  ## Persist the recovery record. The write is durable: the file is
  ## synchronised, it is renamed into place, and its directory is
  ## synchronised too.
  let node = recordToJson(record)
  writeFileDurable(store.recordPath, node.pretty(2) & "\n")

proc appendJournal*(store: Store, event: JsonNode) =
  ## The journal is an append-only account of what the controller did.
  var handle = open(store.journalPath, fmAppend)
  try:
    handle.write(event.pretty(2) & "\n")
    handle.flushFile()
    discard posix.fsync(cint(getFileHandle(handle)))
  finally:
    handle.close()

proc journalEvent*(state: string, detail: JsonNode = nil): JsonNode =
  result = newJObject()
  result["at"] = %wallClockSeconds()
  result["state"] = %state
  if detail != nil:
    result["detail"] = detail
