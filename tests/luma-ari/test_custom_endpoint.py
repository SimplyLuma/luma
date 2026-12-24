# SPDX-License-Identifier: Apache-2.0
import io
import json
import unittest
from unittest.mock import patch

from ari import custom_endpoint


class CustomEndpoint(unittest.TestCase):
    def test_normalise_url_accepts_base_or_chat_completions_url(self):
        self.assertEqual(custom_endpoint.normalise_url("https://example.test"), "https://example.test/v1")
        self.assertEqual(custom_endpoint.normalise_url("https://example.test/v1"), "https://example.test/v1")
        self.assertEqual(custom_endpoint.normalise_url("https://example.test/v1/chat/completions"),
                         "https://example.test/v1")

    def test_catalogue_reads_openai_models(self):
        response = io.BytesIO(json.dumps({"data": [{"id": "local-model", "name": "Local model"},
                                                    {"id": "second"}]}).encode())
        response.__enter__ = lambda: response
        response.__exit__ = lambda *_: None
        with patch("ari.custom_endpoint.urllib.request.urlopen", return_value=response) as opened:
            found = custom_endpoint.catalogue("http://localhost:8000", "secret")
        self.assertEqual(found, [{"id": "local-model", "name": "Local model"},
                                 {"id": "second", "name": "second"}])
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, "http://localhost:8000/v1/models")
        self.assertEqual(request.headers["Authorization"], "Bearer secret")


if __name__ == "__main__":
    unittest.main()
