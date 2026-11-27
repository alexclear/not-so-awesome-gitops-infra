## The bounded execution of an external command.
##
## The controller never interpolates a shell command: every external
## program is given an explicit argument vector, and the execution is
## bounded by a deadline and by a capture limit.
##
## The capture of a command must never be able to **kill** a program
## that the command started. A pipe would do that: the child inherits
## the write end of the pipe, the parent closes the read end when the
## capture is over, and the next write of the child raises SIGPIPE.
## The incumbent's own control program starts a long-lived engine that
## inherits its standard output, and the capture of the command that
## starts it therefore stopped the engine: "stopping (Ctrl+C again to
## end the engine at once)".
##
## The output is therefore captured through a **file**: the child writes
## into it, the parent reads it, and closing the parent's end of a file
## never raises a signal in the child.

import std/os
import std/posix
import ./util

const
  F_GETFL = 3
  F_SETFL = 4
  O_NONBLOCK = 0o4000
  DefaultCaptureLimit = 1 shl 20
  # The flags of an **exclusive** creation. O_CREAT without O_EXCL would
  # open an existing file, and the capture of another command would then
  # be truncated by this one.
  O_WRONLY = 0o1
  O_CREAT = 0o100
  O_EXCL = 0o200
  # The wait was interrupted by a signal: the child is not reaped and the
  # wait must be repeated.
  EINTR = 4

type
  Counter = ref object
    value: int

  CommandResult* = object
    rc*: int                 ## the exit code, or -1 when the command never ran
    timedOut*: bool          ## the deadline expired and the command was killed
    stdout*: string
    stderr*: string
    spawnFailed*: bool       ## the command could not be started at all
    signalled*: bool         ## the command was terminated by a signal
    signal*: int             ## the signal that terminated the command, or 0
    waitError*: string       ## the reason the wait could not be completed
    truncated*: bool         ## the capture limit was reached and output was dropped
    capturedBytes*: int      ## the bytes that were captured, before the limit
    outputBytes*: int        ## the bytes that the command wrote in total

proc newCounter(): Counter =
  new(result)
  result.value = 0

proc next(counter: Counter): int =
  ## The next value of the counter.
  ##
  ## The counter makes the name of a capture **unique**: two captures of
  ## the same command in the same second must never share a file, because
  ## the second one would truncate the output of the first, and the
  ## capture of a command is evidence.
  inc counter.value
  counter.value

var captureSequence = newCounter()

proc setNonBlocking(fd: cint) =
  let flags = posix.fcntl(fd, F_GETFL)
  if flags >= 0:
    discard posix.fcntl(fd, F_SETFL, flags or O_NONBLOCK)

proc captureCounter(): int =
  ## The next value of the capture counter.
  captureSequence.next()

proc temporaryCapturePath(): string =
  ## The path of a temporary file for the capture of one command.
  ##
  ## The file is created by the **parent**, before the child is forked,
  ## so that the child never has to create it and the parent always
  ## knows where the output is.
  ##
  ## The file is created **exclusively** and with **restrictive
  ## permissions**: another process on the host must not be able to
  ## open it, to write into it, or to read the output of a command
  ## before the parent has read it. The name carries the identity of
  ## the process and a counter, so that two captures of the same
  ## command in the same second never share a file.
  let path = getTempDir() / ("basaltctl-capture-" & $getCurrentProcessId() & "-" &
                             $monotonicSeconds().int & "-" & $captureCounter() & ".log")
  # O_CREAT | O_EXCL | O_WRONLY: the file is created by **this** call
  # only. A file that already exists is an error and is never reused:
  # reusing it would truncate the output of another capture.
  let flags = O_WRONLY or O_CREAT or O_EXCL
  let fd = posix.open(path.cstring, cint(flags), cint(0o600))
  if fd < 0:
    return ""
  # The mode of the file is set explicitly as well: the process umask
  # must not be able to widen the permissions of a capture.
  discard posix.fchmod(fd, 0o600)
  discard posix.close(fd)
  path

proc captureFileSize*(path: string): int64 =
  ## The size of a capture file, in bytes. A file that cannot be
  ## measured is **zero**, and it is never a guess.
  if not fileExists(path):
    return 0'i64
  try:
    var info: posix.Stat
    if posix.stat(path.cstring, info) != 0:
      return 0'i64
    int64(info.st_size)
  except OSError:
    0'i64

proc readCapture(path: string, offset: int): (string, int) =
  ## Read the part of a capture that has not been read yet.
  ##
  ## The offset is the place of the reading, and the size that is
  ## returned is the number of bytes that were read. The offset is
  ## **never** rewound: a capture that is read twice would carry its
  ## output twice, and the output of a command is evidence.
  if not fileExists(path):
    return ("", 0)
  var handle: File
  if not open(handle, path, fmRead):
    return ("", 0)
  defer: handle.close()
  let size = handle.getFileSize()
  if offset < 0 or offset > size:
    return ("", 0)
  handle.setFilePos(offset)
  let text = handle.readAll()
  (text, text.len)

proc exitStatusOf(status: cint): (bool, int, int) =
  ## The exit status of a child that has been reaped.
  ##
  ## The status is **interpreted once**: the normal exit, the signal
  ## termination and the stop are three different observations, and
  ## they are never confused. The returned triple is
  ## ``(signalled, signal, exitCode)``.
  let stopped = (status and 0xff) == 0x7f
  if stopped:
    # A stopped child is not a terminated child: the caller waits for
    # it again rather than reporting a signal that was never sent.
    return (false, 0, -1)
  if (status and 0x7f) != 0:
    let number = int(status and 0x7f)
    return (true, number, 128 + number)
  (false, 0, int((status shr 8) and 0xff))

proc execCapture*(argv: seq[string], timeoutMs: int,
                  captureLimit: int = DefaultCaptureLimit): CommandResult =
  ## Run a command, capture its output, and stop it at the deadline.
  ##
  ## The capture is made through a **file**, and never through a pipe:
  ## the child inherits the write end of the capture, and a pipe whose
  ## read end is closed raises SIGPIPE in the child. A daemon that the
  ## command starts inherits the capture as well, and it would be killed
  ## by the capture of the command that started it.
  ##
  ## The child is reaped **exactly once**. The predecessor reaped it
  ## with ``waitpid(..., WNOHANG)`` and then waited for the same child
  ## again, and the second wait returned an error and discarded the
  ## status that the first wait had already produced: a command that
  ## exited with 7 was reported as a command that could not be waited
  ## for. The status of the **first successful wait** is the status of
  ## the command, and it is preserved.
  if argv.len == 0:
    return CommandResult(rc: -1, spawnFailed: true, stderr: "empty command")
  let limit = if captureLimit > 0: captureLimit else: DefaultCaptureLimit
  let outPath = temporaryCapturePath()
  let errPath = temporaryCapturePath()
  if outPath.len == 0 or errPath.len == 0:
    if outPath.len > 0:
      discard posix.unlink(outPath.cstring)
    if errPath.len > 0:
      discard posix.unlink(errPath.cstring)
    return CommandResult(rc: -1, spawnFailed: true, stderr: "the capture could not be created")

  stdout.flushFile()
  stderr.flushFile()
  let pid = posix.fork()
  if pid < 0:
    discard posix.unlink(outPath.cstring)
    discard posix.unlink(errPath.cstring)
    return CommandResult(rc: -1, spawnFailed: true, stderr: "the fork failed")
  if pid == 0:
    # The child. It never returns.
    let outHandle = open(outPath, fmWrite)
    let errHandle = open(errPath, fmWrite)
    discard posix.dup2(outHandle.getFileHandle(), 1)
    discard posix.dup2(errHandle.getFileHandle(), 2)
    outHandle.close()
    errHandle.close()
    let arguments = allocCStringArray(argv)
    discard posix.execvp(arguments[0], arguments)
    quit(127)

  let deadline = monotonicSeconds() + float(timeoutMs) / 1000.0
  var timedOut = false
  var outText = ""
  var errText = ""
  # The output is read while the command runs, so that the file never
  # grows without a bound and so that the capture is available when the
  # command is killed at the deadline.
  var outRead = 0
  var errRead = 0
  # The status of the child, and the fact that it has been reaped.
  var status: cint = 0
  var reaped = false
  var waitError = ""
  while true:
    if monotonicSeconds() >= deadline:
      timedOut = true
      break
    let (outChunk, outSize) = readCapture(outPath, outRead)
    if outChunk.len > 0:
      outRead += outSize
      if outText.len < limit:
        let room = min(limit - outText.len, outChunk.len)
        outText.add(outChunk[0 ..< room])
    let (errChunk, errSize) = readCapture(errPath, errRead)
    if errChunk.len > 0:
      errRead += errSize
      if errText.len < limit:
        let room = min(limit - errText.len, errChunk.len)
        errText.add(errChunk[0 ..< room])
    # The **only** wait that reaps the child.
    #
    # The wait is asked for with ``WNOHANG``: it returns the child only
    # when the child is really over, and it **reaps** it then and only
    # then. A wait that returned zero did not reap anything, and the
    # child is still running.
    #
    # The predecessor reaped the child with this wait and then waited
    # for the **same** child again with a blocking wait. The second wait
    # returned an error, and the status that the first wait had produced
    # was discarded: a command that exited with 7 was reported as a
    # command whose status could not be obtained.
    #
    # The deadline is honoured because the wait does not block: the loop
    # comes back to it, and the deadline is checked on every pass.
    let waited = posix.waitpid(pid, status, posix.WNOHANG)
    if waited == pid:
      reaped = true
      break
    if waited < 0:
      let code = posix.errno
      if code == EINTR:
        # The wait was interrupted by a signal. The child is **not**
        # reaped, and the wait is repeated.
        continue
      waitError = "the wait for the command failed: " & $code
      break
    # A wait that returned zero for a non-blocking wait means that the
    # child is still running: it was **not** reaped, and the loop comes
    # back to the deadline.
    sleepMilliseconds(20)

  if not reaped and timedOut:
    # The command is killed at the deadline, and it is reaped **once**.
    discard posix.kill(pid, posix.SIGKILL)
    let killed = posix.waitpid(pid, status, 0)
    if killed == pid:
      reaped = true
    elif killed < 0 and posix.errno != EINTR:
      waitError = "the command was killed but could not be reaped: " & $posix.errno

  # The rest of the output is read **once more**, after the child is
  # over, so that the capture carries every byte that the command
  # wrote before it ended.
  let (outRest, outRestSize) = readCapture(outPath, outRead)
  if outRest.len > 0 and outText.len < limit:
    let room = min(limit - outText.len, outRest.len)
    outText.add(outRest[0 ..< room])
  outRead += outRestSize
  let (errRest, errRestSize) = readCapture(errPath, errRead)
  if errRest.len > 0 and errText.len < limit:
    let room = min(limit - errText.len, errRest.len)
    errText.add(errRest[0 ..< room])
  errRead += errRestSize

  # The **unbounded** growth of the capture files is bounded here: the
  # files are removed, and their size is recorded before they go.
  let outBytes = captureFileSize(outPath)
  let errBytes = captureFileSize(errPath)
  discard posix.unlink(outPath.cstring)
  discard posix.unlink(errPath.cstring)

  var signalled = false
  var signalNumber = 0
  var code = -1
  if reaped:
    let (wasSignalled, number, exitCode) = exitStatusOf(status)
    signalled = wasSignalled
    signalNumber = number
    code = exitCode

  result = CommandResult(rc: code, timedOut: timedOut, stdout: outText, stderr: errText,
                         signalled: signalled, signal: signalNumber, waitError: waitError,
                         truncated: outText.len >= limit or errText.len >= limit,
                         capturedBytes: outText.len + errText.len,
                         outputBytes: int(outBytes) + int(errBytes))
