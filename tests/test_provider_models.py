# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from wirek.plugins.harness.providers.models import fetch_provider_models


class TestProviderModels(unittest.TestCase):
    def test_openai_anthropic_gemini_and_secret_redaction(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path == "/v1/models":
                    if self.headers.get("Authorization") == "Bearer sk-oa-secret":
                        self._json(200, {"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}, {"id": "deepseek-chat"}]})
                        return
                    if self.headers.get("x-api-key") == "sk-ant-secret" and self.headers.get("anthropic-version") == "2023-06-01":
                        self._json(200, {"data": [{"id": "claude-sonnet-4", "display_name": "Claude Sonnet 4"}]})
                        return
                    self._json(401, {"error": "bad key"})
                    return
                if self.path.startswith("/v1beta/models?key=gem-secret"):
                    self._json(200, {
                        "models": [
                            {"name": "models/gemini-2.5-pro", "displayName": "Gemini 2.5 Pro", "supportedGenerationMethods": ["generateContent"]},
                            {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
                        ]
                    })
                    return
                self._json(404, {"error": "not found"})

            def _json(self, code: int, obj: dict[str, Any]) -> None:
                body = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            oa = fetch_provider_models("openai_compatible", base_url=base, api_key="sk-oa-secret")
            self.assertEqual([m["id"] for m in oa], ["deepseek-chat", "deepseek-reasoner"])

            ant = fetch_provider_models("anthropic", base_url=base, api_key="sk-ant-secret")
            self.assertEqual([m["id"] for m in ant], ["claude-sonnet-4"])

            gem = fetch_provider_models("gemini", base_url=base, api_key="gem-secret")
            self.assertEqual([m["id"] for m in gem], ["gemini-2.5-pro"])

            with self.assertRaises(RuntimeError) as ctx:
                fetch_provider_models("openai_compatible", base_url=base, api_key="wrong-key-999")
            self.assertNotIn("wrong-key-999", str(ctx.exception))

            with self.assertRaises(ValueError):
                fetch_provider_models("mock")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
