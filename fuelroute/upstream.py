import json
import ssl
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import truststore
from django.conf import settings

from .errors import ApiError


_TLS = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def get_json(url, provider, *, parse_bad_request=False):
    request = Request(url, headers={"User-Agent": "FuelRouteAssessment/1.0", "Accept": "application/json"})
    try:
        with urlopen(request, timeout=settings.UPSTREAM_TIMEOUT, context=_TLS) as response:
            return json.load(response)
    except HTTPError as exc:
        if exc.code == 400 and parse_bad_request:
            try:
                with exc:
                    return json.load(exc)
            except ValueError:
                pass
        if exc.code == 429:
            raise ApiError(503, "upstream_busy", f"{provider} is busy. Try again shortly.") from exc
        raise ApiError(502, "upstream_error", f"{provider} could not complete the request.") from exc
    except TimeoutError as exc:
        raise ApiError(504, "upstream_timeout", f"{provider} timed out.") from exc
    except (URLError, OSError, ValueError) as exc:
        if isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError):
            raise ApiError(504, "upstream_timeout", f"{provider} timed out.") from exc
        raise ApiError(502, "upstream_error", f"{provider} is temporarily unavailable.") from exc
