"""Opt-in OTLP/HTTP. Only low-cardinality labels, never prompts, SQL or exception text."""

import os
from functools import lru_cache

from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

propagation = TraceContextTextMapPropagator()


@lru_cache
def tracer():
    if not (
        os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT") or os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    ):
        return trace.get_tracer("resolveflow")
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(
        resource=Resource.create({"service.name": os.getenv("OTEL_SERVICE_NAME", "resolveflow")})
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=3)))
    return provider.get_tracer("resolveflow")


def span(name, **kwargs):
    return tracer().start_as_current_span(
        name, record_exception=False, set_status_on_exception=False, **kwargs
    )


def parent():
    headers: dict[str, str] = {}
    propagation.inject(headers)
    return headers.get("traceparent")
