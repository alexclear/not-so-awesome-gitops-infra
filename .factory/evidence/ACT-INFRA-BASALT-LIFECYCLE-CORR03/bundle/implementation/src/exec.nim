## The bounded execution of an external command.
##
## The controller never interpolates a shell command: every external
## program is given an explicit argument vector, and the execution is
## bounded by a deadline and by a capture limit.

import std/posix
import ./util

const
  F_GETFL = 3
  F_SETFL = 4
  O_NONBLOCK = 0o4000
  DefaultCaptureLimit = 1 shl 20

type
  CommandResult* = object
    rc*: int                 ## the exit code, or -1 when the command never ran
    timedOut*: bool          ## the deadline expired and the command was killed
    stdout*: string
    stderr*: string
    spawnFailed*: bool       ## the command could not be started at all

proc setNonBlocking(fd: cint) =
  let flags = posix.fcntl(fd, F_GETFL)
  if flags >= 0:
    discard posix.fcntl(fd, F_SETFL, flags or O_NONBLOCK)

proc drain(fd: cint, sink: var string, limit: int, deadline: float): (bool, bool) =
  ## Read what is available.
  ##
  ## The result carries two facts: whether the pipe reached its end (and
  ## the descriptor must be closed), and whether the deadline expired
  ## **during** the capture. The capture of a chatty command must not be
  ## able to outlive the command's own budget.
  var chunk: array[8192, byte]
  while true:
    if monotonicSeconds() >= deadline:
      return (true, true)
    let count = posix.read(fd, addr chunk[0], chunk.len)
    if count > 0:
      if sink.len < limit:
        let room = min(limit - sink.len, count)
        sink.add(cast[string](chunk.toOpenArray(0, room - 1)))
      continue
    if count == 0:
      return (false, false)
    # A non-blocking read without data is EAGAIN: the pipe is still open.
    return (true, false)

proc execCapture*(argv: seq[string], timeoutMs: int,
                  captureLimit: int = DefaultCaptureLimit): CommandResult =
  ## Run a command, capture its output, and stop it at the deadline.
  if argv.len == 0:
    return CommandResult(rc: -1, spawnFailed: true, stderr: "empty command")
  var outPipe: array[0..1, cint]
  var errPipe: array[0..1, cint]
  if posix.pipe(outPipe) != 0:
    return CommandResult(rc: -1, spawnFailed: true, stderr: "the pipe failed")
  if posix.pipe(errPipe) != 0:
    discard posix.close(outPipe[0])
    discard posix.close(outPipe[1])
    return CommandResult(rc: -1, spawnFailed: true, stderr: "the pipe failed")

  stdout.flushFile()
  stderr.flushFile()
  let pid = posix.fork()
  if pid < 0:
    # A negative value is not a child: it is the failure of the fork. It
    # must never reach the signalling and the waiting logic below, which
    # address one specific child.
    discard posix.close(outPipe[0])
    discard posix.close(outPipe[1])
    discard posix.close(errPipe[0])
    discard posix.close(errPipe[1])
    return CommandResult(rc: -1, spawnFailed: true, stderr: "the fork failed")
  if pid == 0:
    # The child. It never returns.
    discard posix.close(outPipe[0])
    discard posix.close(errPipe[0])
    discard posix.dup2(outPipe[1], 1)
    discard posix.dup2(errPipe[1], 2)
    discard posix.close(outPipe[1])
    discard posix.close(errPipe[1])
    let arguments = allocCStringArray(argv)
    discard posix.execvp(arguments[0], arguments)
    quit(127)

  discard posix.close(outPipe[1])
  discard posix.close(errPipe[1])
  setNonBlocking(outPipe[0])
  setNonBlocking(errPipe[0])

  var outText = ""
  var errText = ""
  var outOpen = true
  var errOpen = true
  let deadline = monotonicSeconds() + float(timeoutMs) / 1000.0
  var timedOut = false

  while outOpen or errOpen:
    let remaining = deadline - monotonicSeconds()
    if remaining <= 0:
      timedOut = true
      break
    var descriptors: array[2, posix.TPollfd] = [
      posix.TPollfd(fd: outPipe[0], events: posix.POLLIN, revents: 0),
      posix.TPollfd(fd: errPipe[0], events: posix.POLLIN, revents: 0)]
    let wait = int(min(remaining * 1000.0, 250.0))
    let ready = posix.poll(addr descriptors[0], posix.Tnfds(2), wait.cint)
    if ready < 0:
      break
    if ready == 0:
      continue
    if outOpen and (descriptors[0].revents and (posix.POLLIN or posix.POLLHUP)) != 0:
      let (stillOpen, expired) = drain(outPipe[0], outText, captureLimit, deadline)
      outOpen = stillOpen
      if expired:
        timedOut = true
        break
    if errOpen and (descriptors[1].revents and (posix.POLLIN or posix.POLLHUP)) != 0:
      let (stillOpen, expired) = drain(errPipe[0], errText, captureLimit, deadline)
      errOpen = stillOpen
      if expired:
        timedOut = true
        break

  if timedOut:
    discard posix.kill(pid, posix.SIGKILL)

  var status: cint = 0
  var waited: posix.Pid = 0
  while true:
    waited = posix.waitpid(pid, status, posix.WNOHANG)
    if waited == pid or waited < 0:
      break
    if monotonicSeconds() >= deadline:
      timedOut = true
      discard posix.kill(pid, posix.SIGKILL)
      waited = posix.waitpid(pid, status, 0)
      break
    sleepMilliseconds(20)

  discard posix.close(outPipe[0])
  discard posix.close(errPipe[0])

  let signalled = (status and 0x7f) != 0
  let code = if signalled: 128 + int(status and 0x7f) else: int((status shr 8) and 0xff)
  result = CommandResult(rc: code, timedOut: timedOut, stdout: outText, stderr: errText)
