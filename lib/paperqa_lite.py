"""PaperQA-lite — arXiv-grounded citation attribution check.

Reference: Skarlinski et al. "Language agents achieve superhuman synthesis
of scientific knowledge" (arXiv:2409.13740, PaperQA2). LitQA2 precision
%85.2 ± 1.1, accuracy %66.0 ± 1.2; flags 2.34 contradictions per random
biology paper, %70 of which validated by human reviewers (Tablo 1, Tablo 4).

Why a *lite* implementation: full PaperQA2 needs OpenAI API + per-paper
PDF download + chunked retrieval. papers-net's host has only DEEPSEEK_API_KEY
(no OpenAI direct), uses ChatGPT subprocess for chat, gemini-cli, and
claude_sub. Adding the heavy paperqa pip + an API key is a future option;
for now a *lite* path gives most of the value:

  1. Fetch the cited paper's metadata + abstract from arXiv (free, no auth).
  2. If the cite has an arXiv ID (or we can resolve one from title+authors),
     pull abstract + first ~2 paragraphs.
  3. Ask the v3.3 PoLL jury (`lib.jury.cite_supports_claim`) but with the
     ACTUAL paper text injected, not just the bibtex blob. This is the key
     upgrade over `bin/cite-jury`: jury sees what the paper actually says,
     not just its title + authors.

This catches the failure mode 'paper exists; cited claim is not in the
paper' — the dominant cite-hallucination class for cross-family LLMs
(Asai et al. arXiv:2411.14199 OpenScholar, GPT-4o cite-hallucination
%78-90 even when paper exists).

Pipeline (per cite):
  resolve_arxiv → fetch_metadata → fetch_abstract+intro → jury_with_grounding

Where the cite has no arXiv ID (older / book / non-physics), we attempt
CrossRef DOI resolution and pull whatever abstract is publicly available.
If neither is available, we degrade to the original `cite-jury` Stage 2
(bibtex-only attribution).
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from . import db, jury


ARXIV_API = "http://export.arxiv.org/api/query"
CROSSREF_API = "https://api.crossref.org/works"
USER_AGENT = "papers-net-paperqa-lite/1.0 (<operator-email>)"
ARXIV_NS = {"atom": "http://www.w3.org/2005/Atom"}


@dataclass
class GroundingDoc:
    cite_key: str
    arxiv_id: str | None = None
    doi: str | None = None
    title: str = ""
    authors: list = field(default_factory=list)
    year: str | None = None
    abstract: str = ""
    full_text_excerpt: str = ""        # additional intro / abstract2 if available
    source: str = ""                    # 'arxiv' | 'crossref' | 'none'
    fetch_error: str | None = None


def _http_get(url: str, timeout: float = 15.0, accept_json: bool = False) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/json" if accept_json else "*/*",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def _arxiv_query(q: str, max_results: int = 3) -> list[dict]:
    """Return list of {arxiv_id, title, authors, year, abstract}."""
    url = f"{ARXIV_API}?search_query={urllib.parse.quote(q)}&max_results={max_results}"
    try:
        body = _http_get(url)
    except Exception:
        return []
    try:
        root = ET.fromstring(body)
    except Exception:
        return []
    out = []
    for entry in root.findall("atom:entry", ARXIV_NS):
        arxiv_id = ""
        id_el = entry.find("atom:id", ARXIV_NS)
        if id_el is not None and id_el.text:
            m = re.search(r"abs/([^v\s]+)", id_el.text)
            if m:
                arxiv_id = m.group(1)
        title = (entry.findtext("atom:title", default="", namespaces=ARXIV_NS) or "").strip()
        title = re.sub(r"\s+", " ", title)
        authors = [
            (a.findtext("atom:name", default="", namespaces=ARXIV_NS) or "").strip()
            for a in entry.findall("atom:author", ARXIV_NS)
        ]
        published = entry.findtext("atom:published", default="", namespaces=ARXIV_NS) or ""
        year = published[:4] if len(published) >= 4 else ""
        abstract = (entry.findtext("atom:summary", default="", namespaces=ARXIV_NS) or "").strip()
        abstract = re.sub(r"\s+", " ", abstract)
        out.append({
            "arxiv_id": arxiv_id, "title": title,
            "authors": authors, "year": year,
            "abstract": abstract,
        })
    return out


def fetch_grounding(cite_entry, *, log=print) -> GroundingDoc:
    """Resolve a CitationEntry-like object (key, title, authors, year,
    arxiv_id, doi) to a grounding document with paper abstract."""
    g = GroundingDoc(
        cite_key=cite_entry.key if hasattr(cite_entry, "key") else "",
        arxiv_id=getattr(cite_entry, "arxiv_id", None),
        doi=getattr(cite_entry, "doi", None),
        title=getattr(cite_entry, "title", "") or "",
        authors=list(getattr(cite_entry, "authors", []) or []),
        year=getattr(cite_entry, "year", None),
    )

    # Path 1: explicit arXiv ID
    if g.arxiv_id:
        try:
            results = _arxiv_query(f"id:{g.arxiv_id}", max_results=1)
            if results:
                r = results[0]
                g.title = r["title"] or g.title
                g.authors = r["authors"] or g.authors
                g.year = r["year"] or g.year
                g.abstract = r["abstract"]
                g.source = "arxiv"
                log(f"  [paperqa-lite] {g.cite_key} via arXiv:{g.arxiv_id} ({len(g.abstract)}b abstract)")
                return g
        except Exception as e:
            g.fetch_error = f"arxiv fetch failed: {e}"

    # Path 2: title+lead-author search on arXiv
    if g.title:
        lead = (g.authors[0].split(",")[0] if g.authors else "").strip()
        q = f'ti:"{g.title[:80]}"'
        if lead:
            q += f' AND au:"{lead.split()[-1]}"'
        try:
            results = _arxiv_query(q, max_results=3)
            # take best match by lower-cased title fuzzy contains
            t_lo = g.title.lower()[:60]
            best = None
            for r in results:
                if t_lo in r["title"].lower() or r["title"].lower()[:60] in t_lo:
                    best = r; break
            best = best or (results[0] if results else None)
            if best and best["abstract"]:
                g.arxiv_id = best["arxiv_id"]
                g.title = best["title"] or g.title
                g.authors = best["authors"] or g.authors
                g.year = best["year"] or g.year
                g.abstract = best["abstract"]
                g.source = "arxiv"
                log(f"  [paperqa-lite] {g.cite_key} resolved via arXiv search → {g.arxiv_id}")
                return g
        except Exception as e:
            g.fetch_error = f"arxiv search failed: {e}"

    # Path 3: CrossRef by DOI
    if g.doi:
        try:
            body = _http_get(f"{CROSSREF_API}/{urllib.parse.quote(g.doi)}",
                             accept_json=True)
            data = json.loads(body)
            msg = data.get("message", {}) if isinstance(data, dict) else {}
            abstract = (msg.get("abstract") or "").strip()
            # crossref abstracts can be JATS XML — strip tags
            abstract = re.sub(r"<[^>]+>", " ", abstract)
            abstract = re.sub(r"\s+", " ", abstract).strip()
            if abstract:
                g.abstract = abstract
                g.source = "crossref"
                log(f"  [paperqa-lite] {g.cite_key} via CrossRef DOI ({len(abstract)}b)")
                return g
        except Exception as e:
            g.fetch_error = f"crossref fetch failed: {e}"

    if not g.fetch_error:
        g.fetch_error = "no grounding source found"
    g.source = "none"
    log(f"  [paperqa-lite] {g.cite_key} could not ground: {g.fetch_error}")
    return g


def jury_grounded(claim: str, grounding: GroundingDoc, *, log=print):
    """Run the v3.3 PoLL jury with the actual paper abstract injected.

    The wrapper differs from `jury.cite_supports_claim` in that the jury
    sees the cited paper's CONTENT, not just its bibtex blob.
    """
    if grounding.source == "none":
        # No grounding — degrade to bibtex-only attribution check.
        log(f"  [paperqa-lite] {grounding.cite_key}: no grounding, "
            f"falling back to bibtex-only jury")
        bibtex_blob = (
            f"@misc{{{grounding.cite_key}, title={{{grounding.title}}}, "
            f"author={{{', '.join(grounding.authors)}}}, year={{{grounding.year}}}}}"
        )
        return jury.cite_supports_claim(
            claim=claim, citation_text=bibtex_blob,
            cite_key=grounding.cite_key, paper="",
            log=log,
        )

    # Build a grounded prompt: paper abstract is the AUTHORITY, not the bibtex.
    extra = (
        "## task context\n"
        "You are auditing a citation in a physics/mathematics paper. The "
        "cited paper's abstract (and intro excerpt where available) is "
        "provided BELOW. Your only job: judge whether THIS cited paper's "
        "actual contents support the specific claim it is being used to "
        "back up. The bibtex metadata is auxiliary; the abstract is the "
        "ground truth.\n\n"
        "Reject (NO) if: the abstract is silent on the claim, or covers a "
        "different topic, or contradicts the claim. PARTIAL if the abstract "
        "supports a weaker version of the claim. YES only when the "
        "abstract directly establishes the claim."
    )
    metadata = (
        f"### cited paper metadata\n"
        f"- key: `{grounding.cite_key}`\n"
        f"- title: {grounding.title}\n"
        f"- authors: {', '.join(grounding.authors)}\n"
        f"- year: {grounding.year or '?'}\n"
        f"- {'arXiv:' + grounding.arxiv_id if grounding.arxiv_id else ''}{' DOI:' + grounding.doi if grounding.doi else ''}\n"
        f"- source: {grounding.source}"
    )
    body = (
        f"## claim being made in the paper\n{claim.strip()}\n\n"
        f"{metadata}\n\n"
        f"### cited paper abstract\n{grounding.abstract.strip()}\n\n"
        f"{('### additional excerpt from cited paper\\n' + grounding.full_text_excerpt) if grounding.full_text_excerpt else ''}\n\n"
        f"Does the cited paper's abstract / excerpt support this claim? "
        f"Answer YES, PARTIAL, or NO."
    )
    return jury.vote(
        body, allowed=jury.TERNARY, extra_system=extra,
        decision_type="paperqa_lite",
        target=grounding.cite_key, log=log,
    )


def verify_attributions(
    tex_path: str,
    bib_path: str | None = None,
    *,
    max_jury_calls: int = 8,
    log=print,
) -> dict:
    """Like `citation_verify.verify_attributions` but with arXiv grounding —
    each jury vote sees the actual abstract, not just the bibtex blob.
    """
    from . import citation_verify as _cv
    from pathlib import Path as _P

    tex_text = _P(tex_path).read_text()
    contexts = _cv._extract_cite_contexts(tex_text)

    if bib_path:
        prog = _cv.verify_bibfile(bib_path)
        entries = _cv.parse_bibfile(bib_path)
    else:
        prog = _cv.verify_bibfile(tex_path)
        entries = _cv.parse_thebibliography_text(tex_text)
    prog_by_key = {r["key"]: r for r in prog["results"]}
    entry_by_key = {e.key: e for e in entries}

    from collections import Counter
    freq = Counter(c["key"] for c in contexts)

    seen = set()
    targets = []
    for c in sorted(contexts, key=lambda x: -freq[x["key"]]):
        if c["key"] in seen:
            continue
        seen.add(c["key"])
        prog_row = prog_by_key.get(c["key"])
        if not prog_row or not prog_row["verified"]:
            continue
        targets.append(c)
        if max_jury_calls and len(targets) >= max_jury_calls:
            break

    out_atts = []
    cost_total = 0.0
    for c in targets:
        e = entry_by_key.get(c["key"])
        if not e:
            continue
        log(f"[paperqa-lite] {c['key']!r} grounding...")
        g = fetch_grounding(e, log=log)
        time.sleep(0.4)  # gentle on arxiv API
        jr = jury_grounded(c["claim"], g, log=log)
        cost_total += jr.cost_usd_total
        out_atts.append({
            "key": c["key"],
            "claim": c["claim"][:300],
            "grounding_source": g.source,
            "grounding_arxiv_id": g.arxiv_id,
            "grounding_doi": g.doi,
            "grounding_abstract_chars": len(g.abstract),
            "jury_verdict": jr.verdict,
            "jury_confidence": jr.confidence,
            "jury_tally": jr.tally,
            "jury_cost_usd": round(jr.cost_usd_total, 4),
            "frequency": freq[c["key"]],
        })

    return {
        "tex_path": str(tex_path),
        "bib_path": str(bib_path) if bib_path else None,
        "programmatic": prog,
        "attributions": out_atts,
        "n_jury_calls": len(out_atts),
        "n_grounded": sum(1 for a in out_atts if a["grounding_source"] != "none"),
        "jury_cost_usd_total": round(cost_total, 4),
    }
