"""Trace an agent with OpenTelemetry, with cost on every span, and keep each run inside its budget.

    import agent_tracer as at

    @at.traced_model(provider="anthropic")
    def ask(messages, model="claude-opus-5-5", max_tokens=1024): ...

    with at.run("support-agent", budget=at.Budget(usd=2.00)):
        ...

See agent_tracer.defaults for what `at.run` sets up, and agent_tracer.tracer.Tracer to set it up yourself.
"""

__version__ = "0.1.0"

from .defaults import configure, default_tracer, run  # noqa: E402
from .guard import Budget, RunStopped, ToolBlocked  # noqa: E402
from .shared import SharedBudget  # noqa: E402
from .tracer import Tracer, current_run, traced_model, traced_tool  # noqa: E402

__all__ = ["Budget", "RunStopped", "SharedBudget", "ToolBlocked", "Tracer", "configure", "current_run", "default_tracer", "run", "traced_model", "traced_tool"]
