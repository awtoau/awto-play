"""ph_waterfall.py — network waterfall + outlier detection for one page (ported from the orphaned
powderhounds Node/Playwright clone's ph-waterfall.mjs; awto-play works on CDP directly instead).

- Drives the shared engine's `capture` op (engine/server.py): one navigation, cache disabled for a
  real cold round-trip, network timeline + web-vitals pulled from the Performance API.
- Outlier detection: the page document (uncacheable) vs everything else. Rows over OUTLIER_MS are
  shown individually; the rest are summarised as one "fast/cached pack" bar (median + count <30ms).
- Cloudflare cache status (`cf-cache-status` response header) is counted into the fast-pack summary
  when present, so a HIT-heavy page reads as "the CDN is doing its job" rather than just "fast".

Usage:
    python scripts/ph_waterfall.py [URL] [--port N] [--profile NAME]

Output: tmp/waterfall.json (raw capture), tmp/waterfall.svg (bars), tmp/waterfall.html (viewer).
Log: tmp/logs/ph-waterfall.log
"""
import argparse
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
from engine import connect  # noqa: E402

TMP = os.path.join(REPO, "tmp")
LOGDIR = os.path.join(TMP, "logs")
LOG = os.path.join(LOGDIR, "ph-waterfall.log")
DEFAULT_URL = "https://www.powderhounds.com/"
OUTLIER_MS = 150          # a resource at/above this is shown as its own row, not folded into "fast"
FAST_UNDER_MS = 30        # counted separately in the fast-pack summary: "how many were near-instant"
# capture()'s whole-op timeout: a real page + up to 20 solve tries (connect.solve_timeout) + margin
# for the settle sleeps either side of it.
CAPTURE_TIMEOUT = connect.solve_timeout(20) + 30


def log(msg):
    print(msg, flush=True)
    os.makedirs(LOGDIR, exist_ok=True)
    with open(LOG, "a") as f:
        f.write(msg + "\n")


def build_rows(doc_ms, resources, network):
    """(rows, fast_summary) — doc row first, then outliers sorted slow-first, then one fast-pack row.

    `resources` (Performance API, has `dur`) carries timing; `network` (CDP response headers, has
    `cf`) carries Cloudflare cache status. Joined by url — the two capture() sub-objects this data
    is split across.
    """
    cf_by_url = {r["url"]: r.get("cf") for r in network if r.get("url")}
    sorted_res = sorted(resources, key=lambda r: -r["dur"])
    outliers = [r for r in sorted_res if r["dur"] >= OUTLIER_MS]
    fast = [r for r in sorted_res if r["dur"] < OUTLIER_MS]
    fast_sorted = sorted(r["dur"] for r in fast)
    fast_med = fast_sorted[len(fast_sorted) // 2] if fast_sorted else 0
    fast_under = sum(1 for d in fast_sorted if d < FAST_UNDER_MS)
    cf_hits = sum(1 for r in fast if (cf_by_url.get(r["name"]) or "").upper() == "HIT")
    rows = [{"name": "PAGE DOCUMENT (navigation)", "dur": doc_ms, "kind": "doc"}]
    for r in outliers:
        name = (r.get("type", "") + " " + r["name"].rsplit("/", 1)[-1].split("?")[0])[:46]
        rows.append({"name": name, "full": r["name"], "dur": r["dur"], "kind": "outlier"})
    rows.append({"name": f"{len(fast)} fast assets — median {fast_med}ms, {fast_under} under "
                         f"{FAST_UNDER_MS}ms, {cf_hits} CF cache HIT", "dur": fast_med, "kind": "fast"})
    summary = {"count": len(fast), "median_ms": fast_med, "under_30ms": fast_under, "cf_hits": cf_hits}
    return rows, summary


def render_svg(rows, title):
    width, row_h = 1000, 22
    max_t = max((r["dur"] for r in rows), default=1) or 1
    scale = (width - 470) / max_t
    color = {"doc": "#d11", "outlier": "#e8920a", "fast": "#2a8a2a"}
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{len(rows)*row_h+50}" '
          f'font-family="monospace" font-size="11">']
    out.append(f'<text x="8" y="16" font-size="14" font-weight="bold">{title}</text>')
    for i, r in enumerate(rows):
        y = i * row_h + 36
        w = max(r["dur"] * scale, 2)
        c = color[r["kind"]]
        weight = "bold" if r["kind"] == "doc" else "normal"
        out.append(f'<text x="8" y="{y+12}" fill="{c}" font-weight="{weight}">{r["name"]}</text>')
        out.append(f'<rect x="460" y="{y+1}" width="{w}" height="{row_h-6}" fill="{c}" rx="2"/>')
        out.append(f'<text x="{460+w+4}" y="{y+12}" fill="#333">{r["dur"]}ms</text>')
    out.append("</svg>")
    return "".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("url", nargs="?", default=DEFAULT_URL)
    ap.add_argument("--port", type=int, help="engine port (default: shared 8731, or --profile's)")
    ap.add_argument("--profile", help="named persistent profile (own engine port, #54)")
    a = ap.parse_args()

    os.makedirs(TMP, exist_ok=True)
    port = connect.ensure(a.port, profile=a.profile)
    log(f"capturing {a.url} (port {port})")
    r = connect.op("capture", port=port, url=a.url, timeout=CAPTURE_TIMEOUT)

    with open(os.path.join(TMP, "waterfall.json"), "w") as f:
        json.dump(r, f, indent=2)

    nav = (r.get("vitals") or {}).get("nav") or {}
    resources = (r.get("vitals") or {}).get("resources") or []
    network = r.get("network") or []
    doc_ms = nav.get("load") or nav.get("dcl") or 0
    rows, fast_summary = build_rows(doc_ms, resources, network)
    title = f"{a.url} — page doc {doc_ms}ms vs {len(resources)} resources"
    svg = render_svg(rows, title)
    with open(os.path.join(TMP, "waterfall.svg"), "w") as f:
        f.write(svg)
    with open(os.path.join(TMP, "waterfall.html"), "w") as f:
        f.write(f'<!doctype html><title>waterfall</title><body style="font-family:sans-serif">'
               f'<h2>{title}</h2>{svg}</body>')

    slow = sum(1 for res in resources if res["dur"] > OUTLIER_MS)
    log(f"done: doc={doc_ms}ms ttfb={nav.get('ttfb')}ms resources={len(resources)} "
       f"outliers={slow} fast_pack={fast_summary}")
    print(f"\nPAGE DOCUMENT: {doc_ms}ms (TTFB {nav.get('ttfb')}ms)")
    print(f"resources: {len(resources)}, {slow} over {OUTLIER_MS}ms, "
         f"fast pack median {fast_summary['median_ms']}ms ({fast_summary['cf_hits']} CF cache HIT)")
    print(f"written: {os.path.join(TMP, 'waterfall.svg')}, waterfall.html, waterfall.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
