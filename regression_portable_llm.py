"""Portable home + local LLM providers regression (2026-12-17)."""
import os, sys, tempfile, pathlib
sys.path.insert(0, "production/server")
os.environ.setdefault("DATABASE_URL", "sqlite:///" + tempfile.mktemp(suffix=".db"))

from app import llm

# default provider is NVIDIA cloud
os.environ.pop("ARIES_LLM_PROVIDER", None)
assert llm.provider() == "nvidia"
assert llm.base_url() == "https://integrate.api.nvidia.com/v1"
assert llm.default_model()

# local providers: defaults, no key needed
for name, url in [("ollama", "http://127.0.0.1:11434/v1"),
                  ("lmstudio", "http://127.0.0.1:1234/v1"),
                  ("llamacpp", "http://127.0.0.1:8080/v1")]:
    os.environ["ARIES_LLM_PROVIDER"] = name
    os.environ.pop("ARIES_LLM_BASE_URL", None)
    os.environ.pop("ARIES_LLM_MODEL", None)
    assert llm.base_url() == url, name
    assert llm._headers().get("Authorization") is None, name
    try:
        llm._resolve_model(None); assert False, name
    except llm.AriesLLMError as e:
        assert "No model chosen" in str(e)
    st = llm.llm_status(timeout=1)  # nothing running: honest unreachable
    assert st["reachable"] is False and st["models"] == []

# config switch persists engine.json in ARIES_HOME (portable data folder)
with tempfile.TemporaryDirectory() as home:
    os.environ["ARIES_HOME"] = home
    st = llm.set_llm_config("ollama", model="llama3.1:8b")
    assert st["provider"] == "ollama" and st["model"] == "llama3.1:8b"
    import json
    saved = json.loads((pathlib.Path(home) / "engine.json").read_text())
    assert saved == {"provider": "ollama", "model": "llama3.1:8b", "base_url": ""}
    try:
        llm.set_llm_config("bogus"); assert False
    except llm.AriesLLMError:
        pass

# chat against a fake local OpenAI-compatible server
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        body = b'{"data":[{"id":"fake-1"}]}'
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0)); self.rfile.read(n)
        body = b'{"choices":[{"message":{"content":"local hello"},"finish_reason":"stop"}]}'
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
srv = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ["ARIES_LLM_PROVIDER"] = "custom"
os.environ["ARIES_LLM_BASE_URL"] = f"http://127.0.0.1:{srv.server_port}/v1"
os.environ["ARIES_LLM_MODEL"] = "fake-1"
assert llm.chat([{"role": "user", "content": "hi"}]) == "local hello"
st = llm.llm_status()
assert st["reachable"] and st["models"] == ["fake-1"]
srv.shutdown()
print("portable/llm regression: all passed")
