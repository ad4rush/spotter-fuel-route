import json
from time import perf_counter

from django.core.exceptions import RequestDataTooBig
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from .errors import ApiError
from .locations import parse_location
from .planner import plan_trip


@require_safe
def explorer(request):
    return render(request, "explorer.html")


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
        response = JsonResponse(plan_trip(start, finish), json_dumps_params={"separators": (",", ":")})
    except ApiError as exc:
        response = JsonResponse({"error": {"code": exc.code, "message": str(exc)}}, status=exc.status)
        if exc.status == 405:
            response["Allow"] = "POST"
    response["Server-Timing"] = f"app;dur={(perf_counter() - begin) * 1000:.1f}"
    return response
