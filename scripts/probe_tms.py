"""Live read-only checks. Prints field names and types only, never values.

  python scripts/probe_tms.py create-tenant <name>   (run once; writes .env)
  python scripts/probe_tms.py read
"""
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.integrations.tms_client import DEFAULT_BASE_URL, TMSClient  # noqa: E402


def shape(x, depth=0):
    if isinstance(x, dict) and depth < 4:
        return {k: shape(v, depth + 1) for k, v in x.items()}
    if isinstance(x, list):
        return [shape(x[0], depth + 1)] if x else []
    return type(x).__name__


def create_tenant(name):
    env = ROOT / ".env"
    if env.exists():
        sys.exit(".env already exists; not creating another tenant")
    base = os.getenv("TMS_BASE_URL", DEFAULT_BASE_URL)
    # Never retried: tenant creation has no documented idempotency.
    r = httpx.post(f"{base}/v1/sandbox/tenants", json={"name": name}, timeout=15)
    r.raise_for_status()
    data = r.json()
    print("status", r.status_code, "shape", shape(data))
    # The key's field name is undocumented, so keep the whole response privately.
    env.touch(mode=0o600)
    env.write_text("# Set TMS_API_KEY from the response below\nTMS_API_KEY=\n# " + r.text.replace("\n", " ") + "\n")
    print("Response saved to .env (git-ignored).")


if __name__ == "__main__":
    if sys.argv[1:2] == ["create-tenant"] and len(sys.argv) == 3:
        create_tenant(sys.argv[2])
    elif sys.argv[1:] == ["read"]:
        with TMSClient() as c:
            page = c.list_ndr(per_page=2)
            print("ndr", shape(page))
            items = next((v for v in page.values() if isinstance(v, list) and v), None)
            if items and "awb" in items[0]:
                print("shipment", shape(c.get_shipment(items[0]["awb"])))
    else:
        sys.exit(__doc__)
