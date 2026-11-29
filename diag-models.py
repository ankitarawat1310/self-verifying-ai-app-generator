"""Why does the UI not list the OpenAI model? Run: .\.venv\Scripts\python.exe diag-models.py
Loads .env the way the API does (shell variables win), then makes the same /models call. Prints no secrets."""
import os

import httpx
from dotenv import dotenv_values

NAMES = ["SVAGA_LLM_BASE_URL", "SVAGA_LLM_MODEL", "SVAGA_ENABLED_GENERATION_MODELS", "OPENAI_API_KEY", "SVAGA_LLM_API_KEY"]
file = dotenv_values(".env")
eff = {}
print("1. Settings (shell variables override .env when the API starts)")
for n in NAMES:
    s, f = os.environ.get(n), file.get(n)
    eff[n] = s if s is not None else f
    def show(v, secret="KEY" in n):
        return None if v is None else (v[:3] + "...(" + str(len(v)) + " chars)") if secret else v
    note = "  <-- SHELL OVERRIDES .env" if s is not None and s != f else ""
    print(f"   {n}: .env={show(f)!r} shell={show(s)!r}{note}")

base = (eff["SVAGA_LLM_BASE_URL"] or "http://localhost:11434/v1").rstrip("/")
key = eff["OPENAI_API_KEY"] or eff["SVAGA_LLM_API_KEY"] or ""
want = eff["SVAGA_LLM_MODEL"]
print(f"\n2. Calling {base}/models")
try:
    r = httpx.get(base + "/models", headers={"Authorization": "Bearer " + key}, timeout=15)
    print("   HTTP", r.status_code)
    if r.status_code != 200:
        print("   ", r.text[:300])
    else:
        ids = sorted(m["id"] for m in r.json()["data"])
        print(f"   {len(ids)} models; {want!r} listed: {want in ids}")
        if want not in ids:
            print("   similar:", [i for i in ids if "5.4" in i or "mini" in i][:15])
except Exception as e:
    print("   FAILED:", type(e).__name__, e)

print("\n3. API on :8000")
try:
    print("   HTTP", httpx.get("http://localhost:8000/health", timeout=5).status_code)
except Exception as e:
    print("   not reachable:", type(e).__name__)
