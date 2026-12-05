from hashlib import sha256
from secrets import randbelow

from django.core.cache import caches
from django.middleware.gzip import GZipMiddleware, re_accepts_gzip
from django.utils.cache import patch_vary_headers
from django.utils.text import compress_string


class TripGZipMiddleware(GZipMiddleware):
    def process_response(self, request, response):
        if not (
            getattr(response, "cached_trip_body", False)
            and len(response.content) >= 200
            and not response.has_header("Content-Encoding")
            and re_accepts_gzip.search(request.META.get("HTTP_ACCEPT_ENCODING", ""))
        ):
            return super().process_response(request, response)

        patch_vary_headers(response, ("Accept-Encoding",))
        cache = caches["trip_gzip"]
        # The body digest also distinguishes a route recomputed under the same trip key.
        key = sha256(response.content).hexdigest()
        if (compressed := cache.get(key)) is None:
            compressed = compress_string(response.content, max_random_bytes=0)
            if len(compressed) < len(response.content):
                cache.set(key, compressed)

        if self.max_random_bytes:
            # Match Django's random gzip filename padding without recompressing the body.
            padding = b"a" * randbelow(self.max_random_bytes) + b"\0"
            compressed = b"".join((compressed[:3], b"\x08", compressed[4:10], padding, compressed[10:]))
        if len(compressed) >= len(response.content):
            return response

        response.content = compressed
        response.headers["Content-Length"] = str(len(compressed))
        response.headers["Content-Encoding"] = "gzip"
        etag = response.get("ETag")
        if etag and etag.startswith('"'):
            response.headers["ETag"] = "W/" + etag
        return response
