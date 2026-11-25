## The command line of the controller.
##
## The interface is small on purpose: a validation, a status, an
## activation, a restoration and a reconciliation. Every command answers
## with one machine-readable document and with an exit code.

import std/[json, os, strutils]
import ./model
import ./backend
import ./lifecycle
import ./store
import ./util

const
  DefaultConfigPath = "/opt/basalt/basaltctl.json"

type
  Options = object
    command: string
    configPath: string

proc usage(): string =
  "basaltctl validate [--config PATH]\n" &
  "basaltctl status [--config PATH]\n" &
  "basaltctl activate [--config PATH]\n" &
  "basaltctl restore [--config PATH]\n" &
  "basaltctl reconcile [--config PATH]\n"

proc parseOptions(arguments: seq[string]): Options =
  result.command = ""
  result.configPath = getEnv("BASALTCTL_CONFIG", DefaultConfigPath)
  var index = 0
  while index < arguments.len:
    let argument = arguments[index]
    case argument
    of "--config":
      index += 1
      if index >= arguments.len:
        raise newException(ValueError, "--config needs a path")
      result.configPath = arguments[index]
    of "--json":
      discard
    of "--help", "-h":
      raise newException(ValueError, "help")
    else:
      if argument.startsWith("--"):
        raise newException(ValueError, "the option " & argument & " is not known")
      if result.command.len > 0:
        raise newException(ValueError, "only one command is accepted")
      result.command = argument
    index += 1
  if result.command.len == 0:
    raise newException(ValueError, "no command was given")

proc emit(document: JsonNode) =
  stdout.write(document.pretty(2))
  stdout.write("\n")
  stdout.flushFile()

proc run*(arguments: seq[string]): int =
  ## The whole command line. The exit code is the machine-readable result.
  var options: Options
  try:
    options = parseOptions(arguments)
  except ValueError as error:
    stderr.write("basaltctl: " & error.msg & "\n" & usage() & "\n")
    return ExitUsage

  var config: Config
  try:
    config = parseConfig(options.configPath)
  except IOError as error:
    stderr.write("basaltctl: " & error.msg & "\n")
    return ExitUsage
  except ValueError as error:
    stderr.write("basaltctl: " & error.msg & "\n")
    return ExitUsage

  let lifecycle = newLifecycle(config, newHostBackend(config))
  try:
    case options.command
    of "validate":
      emit(lifecycle.validate())
      ExitOk
    of "status":
      emit(lifecycle.status())
      ExitOk
    of "activate":
      let (code, document) = lifecycle.activate()
      emit(document)
      code
    of "restore":
      let (code, document) = lifecycle.restore()
      emit(document)
      code
    of "reconcile":
      let (code, document) = lifecycle.reconcile()
      emit(document)
      code
    else:
      stderr.write("basaltctl: the command " & options.command & " is not known\n" & usage() & "\n")
      ExitUsage
  except LifecycleError as error:
    var document = %* {"command": options.command, "ok": false, "error": error.msg,
                       "exit_code": %error.exitCode}
    if error.detail != nil:
      document["detail"] = error.detail
    emit(document)
    error.exitCode
  except IOError as error:
    stderr.write("basaltctl: " & error.msg & "\n")
    ExitFailed
  except CatchableError as error:
    stderr.write("basaltctl: " & error.msg & "\n")
    ExitFailed
