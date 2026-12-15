"""Provider-neutral tracing port for agent steps, model calls and tool runs.

The harness opens three kinds of spans, named after the OpenTelemetry GenAI semantic conventions:

    invoke_agent {agent}     one dispatch step of a session (gen_ai.conversation.id = session id)
    chat {model}             one model call (gen_ai.request.model, gen_ai.usage.input/output_tokens)
    execute_tool {tool}      one tool run (gen_ai.tool.name, gen_ai.tool.call.id, novex.tool.boundary)

Spans never carry prompts, arguments, results or file contents: only names, ids, counts, durations and
statuses. ``NoTracer`` is the default; ``infrastructure.observability.otel.OtelTracer`` exports when the
operator configures an OTLP endpoint."""
from contextlib import contextmanager


class NoSpan:
    """A span that records nothing."""

    def set(self, **attributes):
        return self

    def fail(self, exc):
        return self


class NoTracer:
    """Tracing switched off: every span is a no-op."""

    enabled = False

    @contextmanager
    def span(self, kind, name, **attributes):
        yield NoSpan()

    def record(self, kind, name, start_ns, end_ns=None, error=None, **attributes):
        """Record a finished operation as a child of the current span (no-op here)."""


def clean(attributes):
    """Keep only attribute values OpenTelemetry accepts, dropping None."""
    return {key: value for key, value in attributes.items()
            if isinstance(value, (str, bool, int, float)) and value is not None}
