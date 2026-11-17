from opentelemetry import trace

tracer = trace.get_tracer(__name__)

def traced(name=None):
    def wrapper(func):
        def inner(*args, **kwargs):
            span_name = name or func.__name__
            with tracer.start_as_current_span(span_name):
                return func(*args, **kwargs)
        return inner
    return wrapper