## A minimal, bounded HTTP client.
##
## The engine's own surface is the only thing the controller speaks to, and
## it is on the loopback interface. The client therefore speaks just enough
## of HTTP/1.1 to make one request, with a deadline and without any
## asynchronous framework.

import std/[net, strutils, options]
import ./util

type
  HttpResponse* = object
    ok*: bool
    status*: int
    body*: string
    error*: string

type
  Target = object
    host: string
    port: int
    prefix: string

proc parseTarget(url: string): Target =
  ## Split ``http://host:port/prefix`` into its parts.
  var rest = url
  if rest.startsWith("http://"):
    rest = rest[7 .. ^1]
  elif rest.startsWith("https://"):
    raise newException(ValueError, "the controller speaks plain HTTP only")
  let slash = rest.find('/')
  var authority = rest
  var prefix = ""
  if slash >= 0:
    authority = rest[0 ..< slash]
    prefix = rest[slash .. ^1]
  let colon = authority.find(':')
  if colon >= 0:
    result.host = authority[0 ..< colon]
    result.port = parseInt(authority[colon + 1 .. ^1])
  else:
    result.host = authority
    result.port = 80
  result.prefix = prefix

proc contentLengthOf(headers: string): int =
  for line in headers.splitLines():
    let lowered = line.toLowerAscii
    if lowered.startsWith("content-length:"):
      return parseInt(line.split(':', 1)[1].strip())
  -1

proc httpRequest*(verb: string, url: string, resource: string,
                  headers: seq[string], body: string,
                  timeoutMs: int): HttpResponse =
  ## Make one request and return the response. The caller gets either a
  ## response or an error, never a partial answer.
  var target: Target
  try:
    target = parseTarget(url)
  except ValueError as error:
    return HttpResponse(ok: false, error: error.msg)

  var request = verb & " " & target.prefix & resource & " HTTP/1.1\r\n"
  request &= "Host: " & target.host & ":" & $target.port & "\r\n"
  request &= "Connection: close\r\n"
  for header in headers:
    request &= header & "\r\n"
  if body.len > 0:
    request &= "Content-Length: " & $body.len & "\r\n"
  request &= "\r\n"
  request &= body

  var socket: Socket
  try:
    socket = newSocket()
    socket.connect(target.host, Port(target.port))
    socket.send(request)
  except OSError as error:
    return HttpResponse(ok: false, error: error.msg)

  var raw = ""
  try:
    while true:
      let chunk = socket.recv(65536, timeoutMs)
      if chunk.len == 0:
        break
      raw.add chunk
      let separator = raw.find("\r\n\r\n")
      if separator >= 0:
        let expected = contentLengthOf(raw[0 ..< separator])
        if expected >= 0 and raw.len >= separator + 4 + expected:
          break
  except IOError as error:
    return HttpResponse(ok: false, error: "the response was not completed: " & error.msg)
  except OSError as error:
    return HttpResponse(ok: false, error: error.msg)
  finally:
    socket.close()

  let separator = raw.find("\r\n\r\n")
  if separator < 0:
    return HttpResponse(ok: false, error: "the answer has no header terminator")
  let head = raw[0 ..< separator]
  let bodyText = if raw.len > separator + 4: raw[separator + 4 .. ^1] else: ""
  let lines = head.splitLines()
  if lines.len == 0:
    return HttpResponse(ok: false, error: "the answer has no status line")
  let fields = lines[0].split(' ')
  if fields.len < 2:
    return HttpResponse(ok: false, error: "the status line is malformed: " & lines[0])
  var code = 0
  try:
    code = parseInt(fields[1])
  except ValueError:
    return HttpResponse(ok: false, error: "the status code is malformed: " & lines[0])
  HttpResponse(ok: true, status: code, body: bodyText)
