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

proc readFileFrom*(path: string, offset: int64): (bool, string) =
  ## Read a file from a **byte offset**, and report the absence of the
  ## file as a fact of its own.
  ##
  ## The offset is the boundary of a shared, append-only log: it is the
  ## exact place where the invocation that is running now began to write.
  ## It is a **content** boundary, and a modification time is not one: a
  ## time is shared by every writer of the file, and it cannot say where
  ## one invocation's writing ended and the next one began.
  ##
  ## A file that is shorter than the offset is returned whole: the log
  ## was replaced rather than appended to, and the whole of it is the
  ## only honest reading.
  if not fileExists(path):
    return (false, "")
  try:
    var handle = open(path, fmRead)
    try:
      let size = handle.getFileSize()
      if offset <= 0 or offset >= size:
        (true, handle.readAll())
      else:
        handle.setFilePos(offset)
        (true, handle.readAll())
    finally:
      handle.close()
  except OSError as error:
    raise newException(IOError,
      "the file " & path & " exists but could not be read: " & error.msg)

proc readLinkFile*(path: string): string =
  ## The target of a symbolic link, or an empty string when the link
  ## cannot be read.
  ##
  ## On Linux ``/proc/self/exe`` is the very file that the running
  ## process executes, and it is the only authority for the identity of
  ## the running artifact.
  var buffer = newString(4096)
  let length = posix.readlink(path.cstring, buffer.cstring, buffer.len)
  if length <= 0:
    return ""
  buffer[0 ..< length]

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

proc utf8Length(first: byte): int =
  ## The length of the UTF-8 sequence that starts with the byte.
  if first < 0x80'u8: 1
  elif (first and 0xe0) == 0xc0'u8: 2
  elif (first and 0xf0) == 0xe0'u8: 3
  elif (first and 0xf8) == 0xf0'u8: 4
  else: 0

proc decodeUtf8Lenient*(text: string): string =
  ## The text with every **invalid** UTF-8 byte replaced by the Unicode
  ## replacement character.
  ##
  ## The recovery record of the predecessor carried the raw bytes of a
  ## digest inside a JSON string, and the document was therefore not
  ## valid UTF-8: the strict parser refused the whole record, and the
  ## controller could not read its own obligation. The lenient decoding
  ## keeps the document parseable, and the legacy identity is then
  ## matched against the legacy digest that was decoded the same way.
  var bytes = newSeq[byte](text.len)
  for index, character in text:
    # The **byte** of the character, and not its code point: the text is
    # a sequence of bytes, and a byte that is not a character is part of
    # the raw digest of the legacy record.
    bytes[index] = byte(ord(character) and 0xff)
  var decoded = ""
  var index = 0
  while index < bytes.len:
    let length = utf8Length(bytes[index])
    if length == 0 or index + length > bytes.len:
      decoded.add "\uFFFD"
      index += 1
      continue
    var valid = true
    for offset in 1 ..< length:
      if (bytes[index + offset] and 0xc0) != 0x80:
        valid = false
        break
    if not valid:
      decoded.add "\uFFFD"
      index += 1
      continue
    var code = int(bytes[index])
    if length == 2:
      code = code and 0x1f
    elif length == 3:
      code = code and 0x0f
    elif length == 4:
      code = code and 0x07
    for offset in 1 ..< length:
      code = (code shl 6) or (int(bytes[index + offset]) and 0x3f)
    # A code point that does not fit in a **character** is written as
    # its escaped form: the identity of the legacy record is compared
    # against a digest that is decoded the same way, and the two
    # therefore agree.
    if code <= 0x7F:
      decoded.add $char(code)
    elif code <= 0x7FF:
      decoded.add $char(0xC0 or (code shr 6))
      decoded.add $char(0x80 or (code and 0x3F))
    elif code <= 0xFFFF:
      decoded.add $char(0xE0 or (code shr 12))
      decoded.add $char(0x80 or ((code shr 6) and 0x3F))
      decoded.add $char(0x80 or (code and 0x3F))
    else:
      decoded.add "\uFFFD"
    index += length
  decoded
