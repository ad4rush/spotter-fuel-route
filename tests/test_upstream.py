import gzip
from email.message import Message
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from django.test import SimpleTestCase

from fuelroute.errors import ApiError
from fuelroute.upstream import get_json


def response(data, encoding=None):
    stream = BytesIO(data)
    stream.headers = Message()
    if encoding:
        stream.headers["Content-Encoding"] = encoding
    return stream


class UpstreamEncodingTests(SimpleTestCase):
    @patch("fuelroute.upstream.urlopen")
    def test_json_with_and_without_gzip(self, open_url):
        raw = b'{"code":"Ok"}'
        for body, encoding in ((raw, None), (gzip.compress(raw), "gzip")):
            with self.subTest(encoding=encoding):
                open_url.return_value = response(body, encoding)
                self.assertEqual(get_json("https://provider.example/", "Test"), {"code": "Ok"})
                request = open_url.call_args.args[0]
                self.assertEqual(request.get_header("Accept-encoding"), "gzip")

    @patch("fuelroute.upstream.urlopen")
    def test_gzipped_no_route_body_is_read_from_http_400(self, open_url):
        stream = response(gzip.compress(b'{"code":"NoRoute"}'), "gzip")
        open_url.side_effect = HTTPError("https://provider.example/", 400, "Bad request", stream.headers, stream)
        self.assertEqual(get_json("https://provider.example/", "Test", parse_bad_request=True), {"code": "NoRoute"})

    @patch("fuelroute.upstream.urlopen")
    def test_malformed_compressed_body_maps_to_bad_gateway(self, open_url):
        for content in (b"not compressed", gzip.compress(b'{"code":"Ok"}')[:-5]):
            with self.subTest(content=content):
                open_url.return_value = response(content, "gzip")
                with self.assertRaises(ApiError) as caught:
                    get_json("https://provider.example/", "Test")
                self.assertEqual(caught.exception.status, 502)
