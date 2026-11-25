## basaltctl -- the lifecycle controller of the Basalt engine.
##
## The controller owns the activation, the restoration and the
## reconciliation of the already-installed Basalt instance. It is a
## compiled, host-local program, and it is the only authority of the
## lifecycle: the Ansible role distributes it, renders its configuration,
## installs its units and invokes it.

import std/os
import ./cli

when isMainModule:
  quit(cli.run(commandLineParams()))
