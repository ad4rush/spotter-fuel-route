import json
from hashlib import sha256
from time import monotonic, perf_counter

from django.conf import settings
from django.core.cache import caches
from django.core.exceptions import RequestDataTooBig
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from .errors import ApiError
from .locations import parse_location
from .planner import plan_trip
from .stations import catalog_revision

_RESPONSE_CACHE_LIMIT = 1024 * 1024


@require_safe
def explorer(request):
    return render(request, "explorer.html")


def trip_response(start, finish):
    revision = catalog_revision()
    key = sha256(repr((settings.OSRM_URL, revision, start, finish)).encode()).hexdigest()
    cache = caches["trip_responses"]
    if (cached := cache.get(key)) is not None:
        response = HttpResponse(cached, content_type="application/json")
        response.cached_trip_body = True
        return response

    plan = plan_trip(start, finish)
    response = JsonResponse(plan.payload, json_dumps_params={"separators": (",", ":")})
    if plan.catalog_revision == revision and len(response.content) <= _RESPONSE_CACHE_LIMIT:
        timeout = cache.default_timeout
        if plan.route_expires_at is not None:
            timeout = min(timeout, plan.route_expires_at - monotonic())
        if timeout > 0:
            cache.set(key, response.content, timeout=timeout)
    return response


def route_api(request):
    begin = perf_counter()
    try:
        if request.method != "POST":
            raise ApiError(405, "method_not_allowed", "Use POST with a JSON body.")
        if request.content_type != "application/json":
            raise ApiError(415, "unsupported_media_type", "Send Content-Type: application/json.")
        try:
            body = json.loads(request.body)
        except RequestDataTooBig as exc:
            raise ApiError(413, "body_too_large", "The request body exceeds 16 KiB.") from exc
        except (ValueError, RecursionError) as exc:
            raise ApiError(400, "invalid_json", "The request body must contain valid JSON.") from exc
        if not isinstance(body, dict) or set(body) != {"start", "finish"}:
            raise ApiError(400, "invalid_request", 'Send a JSON object with "start" and "finish".')
        start = parse_location(body["start"])
        finish = parse_location(body["finish"])
        response = trip_response(start, finish)
    except ApiError as exc:
        response = JsonResponse({"error": {"code": exc.code, "message": str(exc)}}, status=exc.status)
        if exc.status == 405:
            response["Allow"] = "POST"
    response["Server-Timing"] = f"app;dur={(perf_counter() - begin) * 1000:.1f}"
    return response
