"""Operational plumbing: request ids in logs, the health check, and error-tracking scrubbing."""
import contextvars
import logging
import re
import uuid

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.migrations.executor import MigrationExecutor
from django.http import JsonResponse
from django.views.decorators.cache import never_cache

request_id = contextvars.ContextVar("request_id", default="-")
SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class RequestIdMiddleware:
    """Takes X-Request-ID from the proxy (or makes one), puts it on every log line of the request
    and returns it in the response, so a user's error report can be found in the logs."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        incoming = request.META.get("HTTP_X_REQUEST_ID", "")
        rid = incoming if SAFE_REQUEST_ID.match(incoming) else uuid.uuid4().hex
        request.request_id = rid
        token = request_id.set(rid)
        try:
            response = self.get_response(request)
        finally:
            request_id.reset(token)
        response["X-Request-ID"] = rid
        return response


class RequestIdFilter(logging.Filter):
    def filter(self, record):
        record.request_id = request_id.get()
        return True


@never_cache
def healthz(request):
    """For the load balancer and uptime checks: 200 when the database answers and every migration is
    applied, else 503. No authentication and no tenant data."""
    try:
        connection = connections[DEFAULT_DB_ALIAS]
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        executor = MigrationExecutor(connection)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
    except Exception:  # noqa: BLE001 - any failure means "not healthy"
        logging.getLogger("hospitalos.health").exception("Health check failed")
        return JsonResponse({"status": "error", "database": "unavailable"}, status=503)
    if pending:
        return JsonResponse({"status": "error", "migrations": "pending"}, status=503)
    return JsonResponse({"status": "ok"})


SCRUBBED = "[scrubbed]"


def scrub_event(event, hint=None):
    """Sentry `before_send`: keep the URL path, method and stack, drop everything that can carry patient or
    staff data — request body, query string, cookies, headers, user, and local variables in frames."""
    request = event.get("request")
    if request:
        url = request.get("url", "")
        event["request"] = {"method": request.get("method"), "url": url.split("?", 1)[0]}
    event.pop("user", None)
    event.pop("breadcrumbs", None)
    for exc in (event.get("exception") or {}).get("values", []):
        for frame in (exc.get("stacktrace") or {}).get("frames", []):
            frame.pop("vars", None)
    for key in ("extra", "contexts"):
        if key in event:
            event[key] = {k: v for k, v in event[key].items() if k in ("runtime", "os", "trace")}
    return event


def init_sentry(dsn, environment, release):
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration

    sentry_sdk.init(
        dsn=dsn, environment=environment, release=release or None,
        integrations=[DjangoIntegration()],
        send_default_pii=False, include_local_variables=False, max_breadcrumbs=0,
        before_send=scrub_event, traces_sample_rate=0,
    )
