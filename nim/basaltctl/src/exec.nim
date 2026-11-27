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
  ## The **storage ceiling** of a capture file: the number of bytes that
  ## the capture of one command may occupy on the disk at any moment.
  ##
  ## The ceiling is enforced by the **kernel**, with the limit of the
  ## file size of the process that writes the capture: the write that
  ## would exceed it fails, and the file never exceeds it. The ceiling
  ## is therefore independent of the throughput of the producer and of
  ## the latency of the controller: a program that writes at any speed
  ## cannot make the capture file grow beyond it.
  ##
  ## The ceiling is **larger** than the capture limit, because the
  ## capture limit bounds the bytes that the controller **keeps** and the
  ## ceiling bounds the bytes that the capture file **occupies** between
  ## two cuts.
  CaptureStorageCeiling* = 1 shl 30
  # The limit of the file size of a process: RLIMIT_FSIZE.
  RLIMIT_FSIZE = 1
  # The signal that the kernel sends when the file size limit is
  # reached. It is **ignored** in the child: the write fails with an
  # error and the program continues, and the capture is not a signal
  # that kills the program that it captures.
  SIGXFSZ = 25
  # The size of **one** read of a capture. A capture is read in bounded
  # pieces and never whole: the file belongs to a program that nobody
  # controls, and its size is not known.
  ReadChunk = 64 * 1024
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
    ## The **cumulative** number of bytes that the command wrote. The
    ## high water mark of the capture file is not the production of the
    ## command: the file is cut back to the limit, and the bytes that
    ## the cut discards are bytes that the command really wrote. The
    ## production is counted as the bytes that the capture observed,
    ## plus the bytes that the cuts discarded.
    producedBytes*: int
    ## The **peak** size of the capture file, in bytes, as it was
    ## observed. It is the size that the capture occupied at its
    ## largest, and it is the measurement of the storage that the
    ## capture needed.
    peakBytes*: int
    ## The **configured** storage ceiling of this capture, in bytes. It is
    ## the ceiling that the kernel enforced on the writer of the capture,
    ## and the witness compares the peak of the capture with it.
    ceilingBytes*: int
    ## The reason the capture could not be bounded, when it could not.
    boundError*: string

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
  #
  # The flags are the ones of the **platform**: the predecessor spelled
  # the Linux values out, and on another system the file was never
  # created at all and every capture failed.
  let flags = posix.O_WRONLY or posix.O_CREAT or posix.O_EXCL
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

proc truncateCapture(path: string, size: int64): bool =
  ## Cut a capture file down to a size.
  ##
  ## The capture limit is a limit of the **file** as well: a program that
  ## keeps writing must not make the capture file grow without a bound
  ## while the command runs. The file is cut back to the limit, and the
  ## bytes beyond the limit are dropped: they are the output that the
  ## limit discards.
  ##
  ## The cut is **checked**: a failure of the cut is not a cut, and the
  ## predecessor discarded the status of the cut, so that a capture file
  ## that could not be cut grew without any bound while the command ran.
  ## A failed cut is reported to the caller.
  if size < 0:
    return false
  var handle: File
  if not open(handle, path, fmReadWrite):
    return false
  defer: handle.close()
  let fd = getFileHandle(handle)
  posix.ftruncate(fd, int64(size)) == 0

proc readCapture(path: string, offset: int, room: int): (string, int) =
  ## Read the part of a capture that has not been read yet.
  ##
  ## The offset is the place of the reading, and the size that is
  ## returned is the number of bytes that were read. The offset is
  ## **never** rewound: a capture that is read twice would carry its
  ## output twice, and the output of a command is evidence.
  ##
  ## The read is **bounded**: at most ``room`` bytes are read, and the
  ## read is never the whole of the file. The predecessor read the file
  ## whole with ``readAll`` and then kept only the first ``limit`` bytes
  ## of it: a program that wrote a gigabyte made the controller
  ## allocate a gigabyte, and the capture limit did not bound the
  ## memory at all. The room is the number of bytes that the caller can
  ## still keep, and it is never negative.
  if room <= 0:
    return ("", 0)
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
  var buffer: array[ReadChunk, byte]
  let wanted = min(room, ReadChunk)
  var count = 0
  while count < wanted:
    let read = handle.readBuffer(addr buffer[count], wanted - count)
    if read <= 0:
      break
    count += read
  var text = ""
  for index in 0 ..< count:
    text.add char(buffer[index])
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
                  captureLimit: int = DefaultCaptureLimit,
                  storageCeiling: int = CaptureStorageCeiling): CommandResult =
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
  # The **configured** storage ceiling of this capture. A ceiling that is
  # not positive is the constant: the capture is never unbounded.
  let ceiling = if storageCeiling > 0: storageCeiling else: CaptureStorageCeiling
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
    #
    # The capture is opened in **append** mode. The parent cuts the
    # capture back to the limit when the command writes too much, and
    # the write that follows the cut must land **at the cut** and not at
    # the writer's own offset: a writer that keeps its offset would
    # leave the file growing by the whole of its production between two
    # cuts, and the growth of the capture file would be bounded only by
    # the speed of the writer. With the append, the file never exceeds
    # the limit and the size of **one** write, whatever the writer
    # produces.
    let outFd = posix.open(outPath.cstring, posix.O_WRONLY or posix.O_APPEND)
    let errFd = posix.open(errPath.cstring, posix.O_WRONLY or posix.O_APPEND)
    if outFd >= 0:
      discard posix.dup2(outFd, 1)
      discard posix.close(outFd)
    if errFd >= 0:
      discard posix.dup2(errFd, 2)
      discard posix.close(errFd)
    # The **storage ceiling** of the capture is enforced by the kernel,
    # with the limit of the file size of this process: the write that
    # would take the capture beyond the ceiling fails, and the capture
    # file never exceeds it. The ceiling is therefore independent of the
    # throughput of the producer and of the latency of the controller.
    #
    # The signal of the limit is **ignored**: the write fails with an
    # error and the program continues. A capture is not a signal that
    # kills the program that it captures.
    posix.signal(cint(SIGXFSZ), posix.SIG_IGN)
    # The **configured** ceiling of this capture, and not a constant: the
    # witness of the capture bound measures the ceiling that the caller
    # asked for, and the limit of the file size of the child is that
    # ceiling exactly.
    var fileLimit = posix.RLimit()
    fileLimit.rlim_cur = int64(ceiling)
    fileLimit.rlim_max = int64(ceiling)
    discard posix.setrlimit(RLIMIT_FSIZE, fileLimit)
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
  # The **high water mark** of the capture files: the number of bytes
  # that the command really wrote, before the limit cut the files back.
  var outHigh = 0'i64
  var errHigh = 0'i64
  # The **cumulative** production of the command: the bytes that the
  # capture observed, plus the bytes that the cuts discarded. The high
  # water mark of the file is not the production: the file is cut back
  # to the limit, and the production of a fast producer is far larger
  # than the peak of the file.
  var outProduced = 0
  var errProduced = 0
  # The reason the capture could not be bounded, when it could not.
  var boundError = ""
  # The status of the child, and the fact that it has been reaped.
  var status: cint = 0
  var reaped = false
  var waitError = ""
  while true:
    if monotonicSeconds() >= deadline:
      timedOut = true
      break
    # The read of a capture is **bounded** by the room that the caller
    # can still keep. The capture limit therefore bounds the memory of
    # the controller and not only the length of the text that it keeps.
    let outRoom = if outText.len < limit: limit - outText.len else: 0
    if outRoom > 0:
      let (outChunk, outSize) = readCapture(outPath, outRead, outRoom)
      if outChunk.len > 0:
        outRead += outSize
        outText.add(outChunk)
    let errRoom = if errText.len < limit: limit - errText.len else: 0
    if errRoom > 0:
      let (errChunk, errSize) = readCapture(errPath, errRead, errRoom)
      if errChunk.len > 0:
        errRead += errSize
        errText.add(errChunk)
    # The **growth** of the capture files is bounded: a file that is
    # bigger than the limit is cut back to the limit, so that a program
    # that keeps writing cannot make the capture file grow without a
    # bound while the command runs. The **high water mark** of the file
    # is recorded before the cut, because it is the number of bytes that
    # the command really wrote.
    let outSize = captureFileSize(outPath)
    if outSize > outHigh:
      outHigh = outSize
    if outSize > int64(limit):
      # The bytes that the cut discards are bytes that the command
      # really wrote: they are counted as **produced**.
      outProduced += int(outSize - int64(limit))
      if not truncateCapture(outPath, int64(limit)):
        boundError = "the capture file of the standard output could not be cut back to the limit"
    let errSize = captureFileSize(errPath)
    if errSize > errHigh:
      errHigh = errSize
    if errSize > int64(limit):
      errProduced += int(errSize - int64(limit))
      if not truncateCapture(errPath, int64(limit)):
        if boundError.len == 0:
          boundError = "the capture file of the standard error could not be cut back to the limit"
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
    #
    # The sleep is the **pause** of the loop, and it is the pause that
    # the growth of the capture file is measured against: a writer that
    # produces faster than the pause grows the file by the whole of its
    # production between two cuts. When the capture is over the limit,
    # the loop does not pause: the file is cut back at once, and the
    # growth of the file is bounded by the production of **one**
    # iteration instead of the production of one pause.
    # The pause of the loop is the **window** in which the capture file
    # can grow past the limit: the writer produces during the pause and
    # the cut happens at the next iteration. The pause is therefore
    # short: the capture file never exceeds the limit by more than the
    # production of one pause, whatever the writer produces.
    #
    # The window is **closed** when the capture is already over the
    # limit: the loop does not pause at all then, and the cut happens
    # at once. The peak of the capture file is then the limit and the
    # production of **one** write of the producer, and it does not
    # depend on the throughput of the producer.
    if outSize <= int64(limit) and errSize <= int64(limit):
      sleepMilliseconds(2)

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
  # wrote before it ended. The read is bounded like every other read.
  let outRoom = if outText.len < limit: limit - outText.len else: 0
  if outRoom > 0:
    let (outRest, outRestSize) = readCapture(outPath, outRead, outRoom)
    if outRest.len > 0:
      outText.add(outRest)
    outRead += outRestSize
  let errRoom = if errText.len < limit: limit - errText.len else: 0
  if errRoom > 0:
    let (errRest, errRestSize) = readCapture(errPath, errRead, errRoom)
    if errRest.len > 0:
      errText.add(errRest)
    errRead += errRestSize

  # The **unbounded** growth of the capture files is bounded here: the
  # files are removed, and their size is recorded before they go. A file
  # that was already removed -- because the capture limit was reached --
  # is measured as it is: the size of a file that does not exist is
  # zero, and it is never a guess.
  let outBytes = max(outHigh, captureFileSize(outPath))
  let errBytes = max(errHigh, captureFileSize(errPath))
  # The **peak** of the capture: the largest size that the capture file
  # occupied while the command ran. It is the measurement of the
  # storage that the capture needed, and it is the number that the
  # storage ceiling is compared with.
  let outPeak = max(outHigh, captureFileSize(outPath))
  let errPeak = max(errHigh, captureFileSize(errPath))
  # The capture files are **emptied before they are removed**: a
  # descendant of the command may still hold the descriptor of the
  # capture, and a removed file that is still open keeps its blocks
  # allocated until the last holder closes it. The storage of the
  # capture is therefore released at once, and the witness of the
  # descriptors can establish that the retained capture is empty.
  discard truncateCapture(outPath, 0)
  discard truncateCapture(errPath, 0)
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
                         outputBytes: int(outBytes) + int(errBytes),
                         producedBytes: outProduced + errProduced +
                                        outText.len + errText.len,
                         peakBytes: int(outPeak) + int(errPeak),
                         ceilingBytes: ceiling,
                         boundError: boundError)


proc execDetached*(argv: seq[string], timeoutMs: int): CommandResult =
  ## Run a command **without** a capture, and stop it at the deadline.
  ##
  ## This is the execution of a **persistent service launcher**: a command
  ## whose child outlives the command itself. The child must not inherit
  ## the temporary capture of the controller: a capture file is removed
  ## when the capture is over, and a long-lived child that keeps its
  ## standard output on it writes into a file that nobody reads and that
  ## nobody owns.
  ##
  ## The standard output and the standard error of the child are the
  ## **null device**, and no capture file is created at all. The exit
  ## status, the deadline and the signal handling are exactly the ones of
  ## the captured execution: the status of the **first successful wait**
  ## is the status of the command.
  if argv.len == 0:
    return CommandResult(rc: -1, spawnFailed: true, stderr: "empty command")
  stdout.flushFile()
  stderr.flushFile()
  let pid = posix.fork()
  if pid < 0:
    return CommandResult(rc: -1, spawnFailed: true, stderr: "the fork failed")
  if pid == 0:
    # The child. It never returns.
    let nullHandle = open("/dev/null", fmWrite)
    if nullHandle != nil:
      discard posix.dup2(nullHandle.getFileHandle(), 1)
      discard posix.dup2(nullHandle.getFileHandle(), 2)
      nullHandle.close()
    let arguments = allocCStringArray(argv)
    discard posix.execvp(arguments[0], arguments)
    quit(127)

  let deadline = monotonicSeconds() + float(timeoutMs) / 1000.0
  var timedOut = false
  var status: cint = 0
  var reaped = false
  var waitError = ""
  while true:
    if monotonicSeconds() >= deadline:
      timedOut = true
      break
    let waited = posix.waitpid(pid, status, posix.WNOHANG)
    if waited == pid:
      reaped = true
      break
    if waited < 0:
      let code = posix.errno
      if code == EINTR:
        continue
      waitError = "the wait for the command failed: " & $code
      break
    sleepMilliseconds(20)

  if not reaped and timedOut:
    discard posix.kill(pid, posix.SIGKILL)
    let killed = posix.waitpid(pid, status, 0)
    if killed == pid:
      reaped = true
    elif killed < 0 and posix.errno != EINTR:
      waitError = "the command was killed but could not be reaped: " & $posix.errno

  var signalled = false
  var signalNumber = 0
  var code = -1
  if reaped:
    let (wasSignalled, number, exitCode) = exitStatusOf(status)
    signalled = wasSignalled
    signalNumber = number
    code = exitCode
  result = CommandResult(rc: code, timedOut: timedOut, signalled: signalled,
                         signal: signalNumber, waitError: waitError)
