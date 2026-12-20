"""Optional, loopback-only English search rewrite. Disabled unless explicitly requested."""
import json
from urllib.request import ProxyHandler, Request, build_opener

MODEL = "qwen3.5:4b"
SYSTEM = ("Rewrite the user's Chinese request as concise English search terms, preserving named products, "
          "formats and direction of transformation (input to output). Do not solve it, identify tools, "
          "invent names or explain. Return only a single short English search phrase.")


def rewrite(query):
    body = dict(model=MODEL, stream=False, think=False, system=SYSTEM, prompt=query,
                options=dict(temperature=0, num_predict=90, num_ctx=2048))
    req = Request("http://127.0.0.1:11434/api/generate", data=json.dumps(body).encode(),
                  headers={"Content-Type": "application/json"})
    with build_opener(ProxyHandler({})).open(req, timeout=120) as resp:
        result = json.load(resp)
    text = result["response"].strip()
    if not text or result.get("done_reason") == "length":
        raise ValueError("empty or truncated rewrite")
    return text
