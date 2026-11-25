# The build configuration of the lifecycle controller.
#
# The compiler is pinned by `build.sh`, and the options below are the
# ones of the qualified build. The runtime checks stay on: this is a
# low-frequency utility, and a safety check that costs nothing is not
# worth disabling.

switch("define", "release")
switch("mm", "orc")
switch("panics", "on")
switch("stackTrace", "on")
switch("lineTrace", "on")
switch("threads", "off")
switch("styleCheck", "off")
