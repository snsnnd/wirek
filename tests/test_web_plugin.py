# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from wirek.core.context import CancelToken, RunContext
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry
from wirek.plugins.web import (
    SearchResponse,
    SearchResult,
    WebResource,
    WebSearchProvider,
    extract_html_text,
    get_search_provider,
    parse_duckduckgo_html,
    register_search_provider,
    unregister_search_provider,
    validate_public_url,
)


class TestWebPlugin(unittest.TestCase):
    def test_discovery_metadata_mcp_and_skill(self) -> None:
        reg = PluginRegistry()
        reg.discover_package("wirek.plugins")
        self.assertEqual(reg.catalog.list_load_errors(), [])
        self.assertIn("web", {p["id"] for p in reg.catalog.list_packs()})
        self.assertIsNotNone(reg.get_step("web.search"))
        self.assertIsNotNone(reg.get_step("web.fetch"))
        self.assertIsNotNone(reg.get_step("web.providers"))
        self.assertIn("web_list_providers", {t["name"] for t in reg.catalog.list_mcp_tools()})
        self.assertIn("web-research", {s["name"] for s in reg.catalog.list_skills()})

    def test_ssrf_guard_blocks_private_and_local_hosts(self) -> None:
        for bad in (
            "http://127.0.0.1:8080/secret",
            "http://localhost/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/",
            "http://192.168.1.5/",
            "file:///etc/passwd",
        ):
            ok, err = validate_public_url(bad, allow_private_ips=False)
            self.assertFalse(ok, f"should block {bad}")
            self.assertTrue(bool(err))
        ok_allowed, _ = validate_public_url("http://127.0.0.1:8080/ok", allow_private_ips=True)
        self.assertTrue(ok_allowed)

    def test_duckduckgo_html_parser_and_extract_html_text(self) -> None:
        sample = """
        <div class="result">
          <div class="result__body">
            <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fdocs">Example Docs</a>
            <a class="result__snippet">Fast <b>wirek</b> guide &amp; examples.</a>
          </div>
        </div>
        <div class="result">
          <div class="result__body">
            <a class="result__a" href="https://python.org">Python Official</a>
            <div class="result__snippet">Welcome to Python.org</div>
          </div>
        </div>
        """
        items = parse_duckduckgo_html(sample, max_results=5)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].url, "https://example.com/docs")
        self.assertEqual(items[0].title, "Example Docs")
        self.assertEqual(items[0].snippet, "Fast wirek guide & examples.")
        self.assertEqual(items[1].url, "https://python.org")

        title, text = extract_html_text(
            "<html><head><title>Hello  World</title><style>body{color:red}</style></head>"
            "<body><script>alert(1)</script><h1>Heading</h1><p>Paragraph text.</p></body></html>"
        )
        self.assertEqual(title, "Hello World")
        self.assertNotIn("alert(1)", text)
        self.assertNotIn("color:red", text)
        self.assertIn("Heading", text)
        self.assertIn("Paragraph text.", text)

    def test_web_fetch_and_provider_endpoints_loopback(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path == "/page":
                    body = (
                        "<html><head><title>Demo Page</title></head>"
                        "<body><script>bad()</script><p>Hello Wirek</p></body></html>"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/captcha":
                    body = b"<html><body><div class='g-recaptcha'>verify you are human</div></body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/json":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"hello":"world"}')
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n).decode("utf-8"))
                if self.path == "/tavily":
                    if data.get("api_key") != "tv-secret-key":
                        self.send_response(401)
                        self.end_headers()
                        return
                    resp = {"results": [{"title": "T1", "url": "https://t.example/1", "content": "snippet1", "score": 0.9}]}
                elif self.path == "/serper":
                    if self.headers.get("X-API-KEY") != "sp-secret-key":
                        self.send_response(403)
                        self.end_headers()
                        return
                    resp = {"organic": [{"title": "S1", "link": "https://s.example/1", "snippet": "serper snip"}]}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(resp).encode("utf-8"))

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            reg = PluginRegistry()
            reg.discover_package("wirek.plugins")
            ctx = RunContext(run_id="r_web_1")
            ctx.registry = reg

            # 1. SSRF default block against loopback
            r_blocked = ctx.call("web.fetch", {"url": f"http://127.0.0.1:{port}/page"})
            self.assertFalse(r_blocked.ok)
            self.assertIn("SSRF", r_blocked.error)

            # 2. Explicit allow_private_ips=True extracts HTML cleanly
            r_page = ctx.call("web.fetch", {"url": f"http://127.0.0.1:{port}/page", "allow_private_ips": True})
            self.assertTrue(r_page.ok, r_page.error)
            self.assertEqual(r_page.actual["title"], "Demo Page")
            self.assertIn("Hello Wirek", r_page.actual["content"])
            self.assertNotIn("bad()", r_page.actual["content"])

            # 3. CAPTCHA page fails closed
            r_cap = ctx.call("web.fetch", {"url": f"http://127.0.0.1:{port}/captcha", "allow_private_ips": True})
            self.assertFalse(r_cap.ok)
            self.assertIn("反爬", r_cap.error)

            # 4. 404 fails closed & JSON passthrough works
            self.assertFalse(ctx.call("web.fetch", {"url": f"http://127.0.0.1:{port}/missing", "allow_private_ips": True}).ok)
            r_json = ctx.call("web.fetch", {"url": f"http://127.0.0.1:{port}/json", "allow_private_ips": True})
            self.assertTrue(r_json.ok)
            self.assertEqual(r_json.actual["content"], '{"hello":"world"}')

            # 5. Cancelled token short-circuits
            tok = CancelToken()
            tok.cancel("stop")
            ctx_c = RunContext(run_id="r_web_c", cancel_token=tok)
            ctx_c.registry = reg
            self.assertFalse(ctx_c.call("web.fetch", {"url": f"http://127.0.0.1:{port}/page", "allow_private_ips": True}).ok)

            # 6. Tavily & Serper providers against loopback mocks
            wres_t = WebResource()
            wres_t.connect({"provider": "tavily", "base_url": f"http://127.0.0.1:{port}/tavily", "api_key": "tv-secret-key"})
            ctx_t = RunContext(run_id="r_tv", resources={"web": wres_t})
            ctx_t.registry = reg
            rt = ctx_t.call("web.search", {"query": "wirek", "max_results": 3})
            self.assertTrue(rt.ok, rt.error)
            self.assertEqual(rt.actual["results"][0]["url"], "https://t.example/1")

            wres_s = WebResource()
            wres_s.connect({"provider": "serper", "base_url": f"http://127.0.0.1:{port}/serper", "api_key": "sp-secret-key"})
            ctx_s = RunContext(run_id="r_sp", resources={"web": wres_s})
            ctx_s.registry = reg
            rs = ctx_s.call("web.search", {"query": "wirek", "max_results": 3})
            self.assertTrue(rs.ok, rs.error)
            self.assertEqual(rs.actual["results"][0]["url"], "https://s.example/1")

            # web.providers reports boolean only, never leaks API key
            rp = ctx_t.call("web.providers", {})
            self.assertTrue(rp.ok)
            self.assertNotIn("tv-secret-key", json.dumps(rp.actual))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_memory_and_custom_provider_in_flow(self) -> None:
        class CustomSearch(WebSearchProvider):
            name = "custom_wiki"
            display_name = "内网 Wiki"

            def search(self, query: str, *, max_results: int = 5, config: dict[str, Any] | None = None, cancel_token: Any = None) -> SearchResponse:
                return SearchResponse(
                    ok=True,
                    provider=self.name,
                    query=query,
                    results=[SearchResult(title="Wiki Doc", url="https://wiki.internal/1", snippet=f"hit:{query}")],
                )

        register_search_provider("custom_wiki", CustomSearch())
        try:
            reg = PluginRegistry()
            reg.discover_package("wirek.plugins")
            mem = get_search_provider("memory")
            mem.seed([{"title": "M1", "url": "https://m.example", "snippet": "mem"}])
            eng = GenericEngine(reg)
            r = eng.run({
                "id": "web_flow",
                "nodes": [
                    {"id": "s1", "action": "web.search", "params": {"query": "harness", "provider": "memory"}},
                    {"id": "s2", "action": "web.search", "params": {"query": "api", "provider": "custom_wiki"}},
                ],
                "edges": [{"from": "s1", "to": "s2", "port": "out"}],
            })
            self.assertTrue(r["summary"]["ok"], r)
            by_id = {s["node_id"]: s["actual"] for s in r["steps"]}
            self.assertEqual(by_id["s1"]["results"][0]["title"], "M1")
            self.assertEqual(by_id["s2"]["results"][0]["snippet"], "hit:api")
        finally:
            unregister_search_provider("custom_wiki")


if __name__ == "__main__":
    unittest.main()
