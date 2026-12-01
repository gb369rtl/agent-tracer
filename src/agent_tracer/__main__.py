"""`python -m agent_tracer ...`: the same as the agent-tracer command (the guard's hooks run it this way, with the
Python agent-tracer is installed in)."""

import sys

from .cli import main

sys.exit(main())
