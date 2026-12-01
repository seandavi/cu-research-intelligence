"""Scrape the CU Anschutz research-core directory + Cancer Center SR pages.

    uv run python shared_resources/scrape.py        # writes catalog.json + pages.jsonl

Sources:
  * https://researchcores.cuanschutz.edu/  — campus directory, one structured detail
    page per core (mission, services, staff, location, categories, website).
  * the CU Cancer Center (UCCC) Shared Resources page — the list of CC SRs and the
    pages each one links to. This is the source of truth for the cancer_center
    annotation.
Then every core's website is crawled one level deep (same path prefix) for free
text: instruments, prices, people, hours. That text goes to pages.jsonl.
"""

from __future__ import annotations

import html
import json
import re
import sys
import time
from collections import Counter
from functools import cache
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

OUT = Path(__file__).parent
CORES = "https://researchcores.cuanschutz.edu"
CC_SR = "https://medschool.cuanschutz.edu/colorado-cancer-center/research/shared-resources"
MAX_SUBPAGES = 15  # ponytail: one level, capped; raise if a core hides content deeper
UA = {"User-Agent": "cu-research-intelligence shared-resources scraper"}

client = httpx.Client(headers=UA, timeout=30, follow_redirects=True)


@cache
def fetch(url: str) -> str | None:
    """GET a page. researchcores.cuanschutz.edu resets connections from the campus
    host, so on a transport error fall back to the r.jina.ai reader (raw HTML)."""
    try:
        r = client.get(url)
        if r.status_code == 200 and "html" in r.headers.get("content-type", ""):
            return r.text
        if r.status_code != 200:
            print(f"  {r.status_code} {url}", file=sys.stderr)
            return None
        return None  # PDFs etc.
    except httpx.TransportError:
        pass
    for attempt in range(3):
        r = client.get(f"https://r.jina.ai/{url}", headers={"X-Return-Format": "html"}, timeout=90)
        if r.status_code == 200:
            return r.text
        time.sleep(5 * (attempt + 1))  # keyless jina is rate limited
    print(f"  jina {r.status_code} {url}", file=sys.stderr)
    return None


def decode_cfemail(hexstr: str) -> str:
    """Cloudflare email obfuscation: first byte is the XOR key."""
    b = bytes.fromhex(hexstr)
    return bytes(c ^ b[0] for c in b[1:]).decode()


def text_of(fragment: str) -> str:
    fragment = re.sub(
        r'<a[^>]*data-cfemail="([0-9a-f]+)"[^>]*>.*?</a>|<span[^>]*data-cfemail="([0-9a-f]+)"[^>]*>.*?</span>',
        lambda m: decode_cfemail(m.group(1) or m.group(2)),
        fragment,
        flags=re.S,
    )
    fragment = re.sub(r"<(script|style|noscript|svg)\b.*?</\1>", " ", fragment, flags=re.S | re.I)
    fragment = re.sub(r"<br\s*/?>|</(p|li|h\d|tr|dd|dt|div)>", "\n", fragment, flags=re.I)
    fragment = html.unescape(re.sub(r"<[^>]+>", " ", fragment)).replace("\xa0", " ")
    lines = (re.sub(r"[ \t]+", " ", ln).strip() for ln in fragment.splitlines())
    return "\n".join(ln for ln in lines if ln)


def page_text(page: str) -> str:
    """Text of <main>, or of <body> minus nav/header/footer when <main> is empty
    (some sites render content outside it)."""
    m = re.search(r"<main\b.*?</main>", page, re.S | re.I)
    text = text_of(m.group(0)) if m else ""
    if len(text) >= 200:
        return text
    body = re.search(r"<body\b.*?</body>", page, re.S | re.I)
    body = body.group(0) if body else page
    return text_of(re.sub(r"<(nav|header|footer)\b.*?</\1>", " ", body, flags=re.S | re.I))


def norm(url: str) -> str:
    s = urlsplit(url.strip())
    return (s.netloc.lower().removeprefix("www.") + s.path.rstrip("/").lower()).replace("%20", " ")


# ---------------------------------------------------------------- researchcores


def core_ids() -> list[int]:
    page = fetch(f"{CORES}/")
    ids = sorted({int(i) for i in re.findall(r'<article[^>]*id="core-(\d+)"', page)})
    print(f"researchcores: {len(ids)} cores")
    return ids


def parse_detail(core_id: int, page: str) -> dict:
    def one(pat):
        m = re.search(pat, page, re.S)
        return text_of(m.group(1)) if m else None

    sections = {
        text_of(h): text_of(body)
        for h, body in re.findall(
            r'<section class="core-detail-section"[^>]*>\s*<h2[^>]*>(.*?)</h2>(.*?)</section>',
            page,
            re.S,
        )
    }
    staff = []
    for entry in re.findall(r'<div class="core-detail-staff-entry">(.*?)</div>', page, re.S):
        role, _, rest = text_of(entry).partition(":")
        staff.append({"role": role.strip(), "name": rest.strip()})
    contact = {
        text_of(dt): text_of(dd)
        for dt, dd in re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", page, re.S)
    }
    website = re.search(r'<a href="([^"]+)"[^>]*class="core-detail-rail-cta"', page)
    website = html.unescape(website.group(1)) if website else None
    if website and "safelinks.protection.outlook.com" in website:
        website = parse_qs(urlsplit(website).query)["url"][0]
    return {
        "id": f"rc-{core_id}",
        "name": one(r'<h1 class="core-detail-title">(.*?)</h1>'),
        "source_url": f"{CORES}/Home/Details?coreId={core_id}",
        "website": website,
        "categories": [
            text_of(c)
            for c in re.findall(
                r'class="core-detail-tag core-detail-tag-category[^"]*"[^>]*>(.*?)</a>', page, re.S
            )
        ],
        "mission": sections.pop("Mission", None),
        "services": sections.pop("Summary of Services", None),
        "other_sections": sections,
        "staff": staff,
        "contact": contact,
    }


# ------------------------------------------------------------- Cancer Center


def cc_shared_resources() -> list[dict]:
    """Accordion on the CC SR page: one card per SR, each with its links."""
    page = fetch(CC_SR)
    out = []
    for title, body in re.findall(
        r'<h4 class="card-title">(.*?)</h4>(.*?)(?=<h4 class="card-title">|</main>)', page, re.S
    ):
        links = [urljoin(CC_SR, html.unescape(h)) for h in re.findall(r'href="([^"#]+)"', body)]
        links = [
            u
            for u in links
            if "cuanschutz.edu" in u and not u.rstrip("/").endswith("shared-resources")
        ]
        out.append({"name": text_of(title), "links": list(dict.fromkeys(links))})
    print(f"cancer center: {len(out)} shared resources")
    return out


def same_site(a: str, b: str) -> bool:
    """One URL is the other, or a path-boundary prefix of it (".../ms-proteomics" vs
    ".../ms-proteomics/home")."""
    a, b = norm(a).removesuffix("/home"), norm(b).removesuffix("/home")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def annotate_cancer_center(cores: list[dict], srs: list[dict]) -> None:
    """Attach each CC SR to campus-directory cores; CC SRs with no directory entry
    become their own record. Sets core["cancer_center"] and core["urls"]."""
    for c in cores:
        c["cancer_center"] = {"status": "none", "cc_shared_resource": None}
        c["urls"] = [c["website"]] if c["website"] else []

    def attach(core, sr, link):
        core["cancer_center"]["cc_shared_resource"] = sr["name"]
        if link not in core["urls"]:
            core["urls"].append(link)

    unmatched = []  # (sr, link) with no URL match
    for sr in srs:
        for link in sr["links"]:
            hits = [c for c in cores if c["website"] and same_site(c["website"], link)]
            for c in hits:
                attach(c, sr, link)
            if not hits:
                unmatched.append((sr, link))
    # Second pass by name: directory entries named "... at the CU Cancer Center"
    # whose website isn't the CC page (e.g. D3SR -> pharmacy site, PSR sub-cores).
    for sr in srs:
        for c in cores:
            n = c["name"].lower()
            if (
                not c["cancer_center"]["cc_shared_resource"]
                and "cancer center" in n
                and sr["name"].lower() in n
            ):
                attach(c, sr, c["website"])
    for sr, link in unmatched:
        owners = [c for c in cores if c["cancer_center"]["cc_shared_resource"] == sr["name"]]
        if not owners:  # CC SR missing from the campus directory: its own record
            owners = [
                {
                    "id": "cc-" + norm(link).rsplit("/", 1)[-1],
                    "name": f"{sr['name']} Shared Resource",
                    "source_url": CC_SR,
                    "website": link,
                    "categories": [],
                    "mission": None,
                    "services": None,
                    "other_sections": {},
                    "staff": [],
                    "contact": {},
                    "cancer_center": {"status": "none", "cc_shared_resource": None},
                    "urls": [],
                }
            ]
            cores.append(owners[0])
        for c in owners:
            attach(c, sr, link)
    # Components: a directory core whose site sits under a CC core's site
    # (Medicinal Chemistry under D3SR's pharmacy page).
    for parent in [c for c in cores if c["cancer_center"]["cc_shared_resource"] and c["website"]]:
        for c in cores:
            if (
                not c["cancer_center"]["cc_shared_resource"]
                and c["website"]
                and norm(c["website"]).startswith(norm(parent["website"]) + "/")
            ):
                attach(c, {"name": parent["cancer_center"]["cc_shared_resource"]}, c["website"])
    for c in cores:
        if c["cancer_center"]["cc_shared_resource"]:
            # ponytail: "operated" = some page for it lives on the CC site; otherwise it
            # is a CC SR component run by another campus unit ("affiliated"). Heuristic.
            on_cc = any("/colorado-cancer-center/" in u for u in c["urls"])
            c["cancer_center"]["status"] = "operated" if on_cc else "affiliated"


# ------------------------------------------------------------------ crawling


def crawl(url: str) -> list[dict]:
    page = fetch(url)
    if not page:
        return []
    pages = [{"url": url, "text": page_text(page)}]
    prefix = urlsplit(url).path.rstrip("/") + "/"
    subs = []
    for h in re.findall(r'href="([^"#]+)"', page):
        u = urljoin(url, html.unescape(h)).split("?")[0]
        s = urlsplit(u)
        if (
            s.netloc == urlsplit(url).netloc
            and s.path.startswith(prefix)
            and not s.path.endswith(".pdf")
        ):
            subs.append(u.rstrip("/"))
    for u in list(dict.fromkeys(subs))[:MAX_SUBPAGES]:
        sub = fetch(u)
        if sub:
            pages.append({"url": u, "text": page_text(sub)})
    return pages


RRID = re.compile(r"([^\n()]*)\(?\s*RRID:?\s*(SCR_\d+)")


def rrids(core: dict, text: str, shared_site: bool) -> list[dict]:
    """RRIDs with the label they're printed next to ("Cytogenetics (RRID: SCR_021991)").
    Directory entries that share one website (the three PSR sub-cores) keep only the
    RRIDs whose label shares a word with their name suffix, so each publication join
    points at the right sub-core."""
    found = {r: label.strip(" ():-").removeprefix("and ") for label, r in RRID.findall(text)}
    suffix = core["name"].rpartition(" - ")[2] if shared_site and " - " in core["name"] else ""
    words = {w for w in re.findall(r"[a-z]{4,}", suffix.lower())}
    return [
        {"rrid": r, "label": label}
        for r, label in sorted(found.items())
        if not words or words & set(re.findall(r"[a-z]{4,}", label.lower()))
    ]


def main() -> None:
    cores = []
    for cid in core_ids():
        page = fetch(f"{CORES}/Home/Details?coreId={cid}")
        if page:
            cores.append(parse_detail(cid, page))
    annotate_cancer_center(cores, cc_shared_resources())

    site_count = Counter(c["website"] for c in cores)
    with (OUT / "pages.jsonl").open("w") as f:
        for c in cores:
            print(f"crawl {c['id']} {c['urls']}")
            pages = list({p["url"]: p for u in c["urls"] for p in crawl(u)}.values())
            text = "\n".join([c["mission"] or "", c["services"] or ""] + [p["text"] for p in pages])
            c["rrids"] = rrids(c, text, site_count[c["website"]] > 1)
            for p in pages:
                f.write(json.dumps({"core_id": c["id"], **p}) + "\n")

    cores.sort(key=lambda c: c["name"].lower())
    (OUT / "catalog.json").write_text(json.dumps(cores, indent=1, ensure_ascii=False) + "\n")
    print(f"wrote {len(cores)} cores")


if __name__ == "__main__":
    main()
