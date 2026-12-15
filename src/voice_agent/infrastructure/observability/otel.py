"""OpenTelemetry adapter for the tracing port, using the GenAI semantic-convention span names.

Uses only ``opentelemetry-api`` at runtime. When the operator sets ``otel_endpoint`` (or the standard
``OTEL_EXPORTER_OTLP_ENDPOINT``) and the optional ``otel`` extra is installed, ``configure`` installs an SDK
tracer provider with a batching OTLP/HTTP exporter; otherwise the API's no-op provider is used."""
from contextlib import contextmanager
import logging

from voice_agent.application.tracing import clean

KINDS = {"agent": "invoke_agent", "chat": "chat", "tool": "execute_tool"}


class OtelSpan:
    def __init__(self, span):
        self.span = span

    def set(self, **attributes):
        self.span.set_attributes(clean(attributes))
        return self

    def fail(self, exc):
        from opentelemetry.trace import Status, StatusCode
        self.span.set_attribute("error.type", type(exc).__name__)
        self.span.set_status(Status(StatusCode.ERROR))
        return self


class OtelTracer:
    """Opens GenAI spans on an OpenTelemetry tracer (the global one unless a provider is given)."""

    enabled = True

    def __init__(self, provider=None, service="novex"):
        from opentelemetry import trace
        self.tracer = (provider or trace.get_tracer_provider()).get_tracer("novex.harness")
        self.service = service

    @contextmanager
    def span(self, kind, name, **attributes):
        operation = KINDS[kind]
        with self.tracer.start_as_current_span(f"{operation} {name}".strip(), record_exception=False,
                                               set_status_on_exception=False) as span:
            wrapped = OtelSpan(span)
            wrapped.set(**{"gen_ai.operation.name": operation, **attributes})
            try:
                yield wrapped
            except BaseException as exc:
                wrapped.fail(exc)
                raise


    def record(self, kind, name, start_ns, end_ns=None, error=None, **attributes):
        """A finished operation as a child of the current span, with its real start and end times."""
        from time import time_ns
        operation = KINDS[kind]
        span = self.tracer.start_span(f"{operation} {name}".strip(), start_time=start_ns)
        wrapped = OtelSpan(span).set(**{"gen_ai.operation.name": operation, **attributes})
        if error is not None:
            wrapped.fail(error)
        span.end(end_time=end_ns or time_ns())


def configure(endpoint, service="novex"):
    """An exporting tracer for endpoint, or None when the SDK extra is missing (logged once)."""
    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    except ImportError:
        logging.getLogger(__name__).warning(
            "Tracing is configured but the OpenTelemetry SDK is missing. Install it with: uv sync --extra otel")
        return None
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces")))
    return OtelTracer(provider, service)
