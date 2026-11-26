## Small shared helpers of the Basalt lifecycle controller.
##
## The controller is a low-frequency, safety-critical utility. The helpers
## below are deliberately explicit: nothing here disables a runtime check,
## and the elapsed times are measured with the monotonic clock only.

import std/[os, strutils, times, monotimes, posix]

const
  NanosPerSecond = 1_000_000_000

proc monotonicSeconds*(): float =
  ## The monotonic clock. A deadline is never measured with the wall
  ## clock, so that a clock adjustment cannot extend or shorten it.
  float(getMonoTime().ticks) / float(NanosPerSecond)

proc wallClockSeconds*(): float =
  ## The wall clock, used for the timestamps of the durable record only.
  now().utc.toTime().toUnix.float

proc sleepMilliseconds*(ms: int) =
  if ms > 0:
    os.sleep(ms)

proc ensureDirectory*(path: string) =
  if path.len > 0 and not dirExists(path):
    createDir(path)

proc fsyncDirectory*(path: string) =
  ## A rename is durable only when the *directory* is synchronised too.
  ##
  ## The synchronisation is **checked**: a failed `fsync()`, and a directory
  ## that cannot even be opened, are errors. A caller that ignores them
  ## would believe that a durable record exists when it does not.
  let fd = posix.open(path.cstring, posix.O_RDONLY)
  if fd < 0:
    raise newException(IOError,
      "the directory " & path & " could not be opened for synchronisation")
  let synced = posix.fsync(fd)
  discard posix.close(fd)
  if synced != 0:
    raise newException(IOError,
      "the directory " & path & " could not be synchronised")

proc writeFileDurable*(path: string, content: string) =
  ## Write a file so that a crash leaves either the previous content or the
  ## new one, and never a truncated mixture of the two.
  ##
  ## The write is **checked**: when the file or its directory cannot be
  ## synchronised, the write is reported as a failure and the caller must
  ## not treat the content as durable.
  let temporary = path & ".partial"
  var handle = open(temporary, fmWrite)
  try:
    handle.write(content)
    handle.flushFile()
    if posix.fsync(cint(getFileHandle(handle))) != 0:
      raise newException(IOError,
        "the file " & temporary & " could not be synchronised")
  finally:
    handle.close()
  moveFile(temporary, path)
  fsyncDirectory(parentDir(path))

proc readFileIfExists*(path: string): (bool, string) =
  ## Read a file, and report its absence as a fact of its own. A missing
  ## file and an unreadable file are different observations: an existing
  ## file that cannot be read is an **error**, never an absence.
  if not fileExists(path):
    return (false, "")
  try:
    (true, readFile(path))
  except OSError as error:
    raise newException(IOError,
      "the file " & path & " exists but could not be read: " & error.msg)

proc readFileOptional*(path: string): (bool, string) =
  ## Read a file whose absence is expected and whose loss is not fatal:
  ## the process table of the kernel and the verification cache. An
  ## unreadable file is reported as an absence here, and only here.
  if not fileExists(path):
    return (false, "")
  try:
    (true, readFile(path))
  except OSError:
    (false, "")

proc tokenizeWords*(text: string): seq[string] =
  ## Split a text into its words. The punctuation is a separator, so that
  ## ``not-ready`` and ``"not ready"`` are the same two words.
  var current = newStringOfCap(64)
  for ch in text:
    if ch.isAlphaNumeric:
      current.add ch
    else:
      if current.len > 0:
        result.add current.toLowerAscii
        current = newStringOfCap(64)
  if current.len > 0:
    result.add current.toLowerAscii

proc isNegatedBefore*(words: seq[string], index: int): bool =
  ## True when the word at ``index`` is negated by the word before it.
  ## The incumbent's own vocabulary uses the phrase "not ready", and that
  ## phrase is **not** evidence that the incumbent is running.
  if index == 0:
    return false
  let previous = words[index - 1]
  previous in ["not", "never", "no", "un", "isnt", "isn", "non"]

proc elapsedSince(startedAt: float): float =
  monotonicSeconds() - startedAt
