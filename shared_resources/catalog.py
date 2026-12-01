"""Query the scraped Shared Resource catalog (catalog.json + pages.jsonl).

Pure functions, no MCP dependency, so server.py stays a thin wrapper and the
tests run without the `sr` extra.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from functools import cache
from pathlib import Path

HERE = Path(__file__).parent
CC_STATUSES = ("operated", "affiliated", "none")


@cache
def cores() -> dict[str, dict]:
    return {c["id"]: c for c in json.loads((HERE / "catalog.json").read_text())}


@cache
def pages() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    with (HERE / "pages.jsonl").open() as f:
        for line in f:
            p = json.loads(line)
            out.setdefault(p.pop("core_id"), []).append(p)
    return out


def summary(c: dict) -> dict:
    return {
        "id": c["id"],
        "name": c["name"],
        "cancer_center": c["cancer_center"],
        "categories": c["categories"],
        "website": c["website"],
        "mission": c["mission"],
    }


def list_resources(cancer_center: str | None = None, category: str | None = None) -> list[dict]:
    out = []
    for c in cores().values():
        if cancer_center and c["cancer_center"]["status"] != cancer_center:
            continue
        if category and not any(category.lower() in k.lower() for k in c["categories"]):
            continue
        out.append(summary(c))
    return out


# Question boilerplate that would otherwise outscore the content words.
STOP = {
    "a",
    "an",
    "and",
    "are",
    "at",
    "can",
    "core",
    "cores",
    "do",
    "does",
    "for",
    "from",
    "get",
    "how",
    "i",
    "in",
    "is",
    "it",
    "me",
    "much",
    "of",
    "on",
    "or",
    "our",
    "the",
    "to",
    "we",
    "what",
    "where",
    "which",
    "who",
    "whom",
    "why",
    "with",
    "you",
}


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


@cache
def _index() -> tuple[dict[str, Counter], dict[str, list[str]], dict[str, float], float]:
    """Per-core token counts (directory fields count 3x), page lines, idf, avg length."""
    counts, lines = {}, {}
    for cid, c in cores().items():
        head = json.dumps([c["name"], c["mission"], c["services"], c["categories"], c["staff"]])
        lines[cid] = list(
            dict.fromkeys(ln for p in pages().get(cid, []) for ln in p["text"].splitlines())
        )
        counts[cid] = Counter(_tokens(head) * 3 + _tokens("\n".join(lines[cid])))
    df = Counter(t for c in counts.values() for t in c)
    n = len(counts)
    idf = {t: math.log(1 + (n - k + 0.5) / (k + 0.5)) for t, k in df.items()}
    avg = sum(c.total() for c in counts.values()) / n
    return counts, lines, idf, avg


def search(query: str, cancer_center: str | None = None, limit: int = 10) -> list[dict]:
    """BM25 over directory fields (3x weight) and crawled page text.
    Returns summaries plus the best-matching lines."""
    # ponytail: BM25 over whole words; add embeddings if paraphrased questions miss
    counts, lines, idf, avg = _index()
    terms = [t for t in set(_tokens(query)) - STOP if t in idf]
    hits = []
    for cid, c in cores().items():
        if cancer_center and c["cancer_center"]["status"] != cancer_center:
            continue
        norm = 1.2 * (0.25 + 0.75 * counts[cid].total() / avg)
        score = sum(idf[t] * counts[cid][t] * 2.2 / (counts[cid][t] + norm) for t in terms)
        if score <= 0:
            continue

        def line_score(ln):
            return sum(idf[t] for t in terms if t in set(_tokens(ln)))

        best = sorted((ln for ln in lines[cid] if line_score(ln) > 0), key=line_score, reverse=True)
        hits.append((score, {**summary(c), "matching_lines": best[:8]}))
    hits.sort(key=lambda h: -h[0])
    return [h for _, h in hits[:limit]]


def get_resource(core_id: str, include_page_text: bool = False) -> dict | None:
    c = cores().get(core_id)
    if c is None:
        return None
    ps = pages().get(core_id, [])
    return {**c, "pages": ps if include_page_text else [p["url"] for p in ps]}


if __name__ == "__main__":  # self-check against the committed catalog
    statuses = {c["cancer_center"]["status"] for c in cores().values()}
    assert statuses <= set(CC_STATUSES), statuses
    for q, want in [
        ("Who is the director of the genomics core?", "Genomics"),
        ("Where can I get CyTOF mass cytometry and how much does it cost?", "Flow Cytometry"),
        ("tissue histology IHC staining", "Histology"),
    ]:
        top = search(q, limit=3)
        assert any(want in r["name"] for r in top), (q, [r["name"] for r in top])
    flow = search("flow cytometry cell sorter", cancer_center="operated")
    assert flow and "Flow Cytometry" in flow[0]["name"], flow[:1]
    assert all(r["cancer_center"]["status"] == "operated" for r in flow)
    assert get_resource(flow[0]["id"])["pages"], "flow core has crawled pages"
    assert search("") == [] and get_resource("nope") is None
    print("ok", len(cores()), "cores")
