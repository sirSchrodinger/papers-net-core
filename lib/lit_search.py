"""Forward prior-art search across Semantic Scholar, OpenAlex, arXiv.

Complements lib/citation_verify (which checks "is this cited paper real?")
by answering the dual question: "what papers exist on this topic?".

Used by worker.py as a pre-fetch hook for `literature` type packets so the
LLM synthesises against grounded retrieval results instead of relying on
its training memory (which is stale and invents references).

All three APIs are free and require no auth.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.parse
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, asdict
from pathlib import Path

ROOT = Path("<home>/papers-net")
DB_PATH = ROOT / "state.db"

USER_AGENT = "papers-net-lit-search/1.0 (<operator-email>)"
ARXIV_API = "http://export.arxiv.org/api/query"
SEMSCHOLAR_API = "https://api.semanticscholar.org/graph/v1/paper/search"
OPENALEX_API = "https://api.openalex.org/works"
INSPIRE_API = "https://inspirehep.net/api/literature"
EUROPEPMC_API = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
ARXIV_NS = {"atom": "http://www.w3.org/2005/Atom"}

CACHE_TTL_SEC = 24 * 3600


@dataclass
class Paper:
    title: str
    authors: list[str]
    year: int | None
    abstract: str
    doi: str = ""
    arxiv_id: str = ""
    citation_count: int = 0
    source: str = ""  # "arxiv" | "semscholar" | "openalex" | "inspire" | "europepmc"
    url: str = ""
    pmid: str = ""    # PubMed ID (biomedical), via Europe PMC

    def key(self) -> str:
        """Dedup key: prefer DOI, then arxiv_id, then PMID, then normalised title."""
        if self.doi:
            return f"doi:{self.doi.lower()}"
        if self.arxiv_id:
            return f"arxiv:{self.arxiv_id.lower()}"
        if self.pmid:
            return f"pmid:{self.pmid.lower()}"
        norm = re.sub(r"[^a-z0-9]+", " ", (self.title or "").lower()).strip()
        return f"title:{norm[:120]}"


# ---- cache ----

def _ensure_cache_table() -> None:
    with sqlite3.connect(str(DB_PATH), timeout=10) as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS lit_cache ("
            "  query_norm TEXT PRIMARY KEY,"
            "  results_json TEXT NOT NULL,"
            "  ts REAL NOT NULL"
            ")"
        )


def _cache_get(query: str) -> list[dict] | None:
    _ensure_cache_table()
    qn = _norm_query(query)
    with sqlite3.connect(str(DB_PATH), timeout=10) as c:
        row = c.execute(
            "SELECT results_json, ts FROM lit_cache WHERE query_norm=?",
            (qn,),
        ).fetchone()
    if not row:
        return None
    payload, ts = row
    if time.time() - ts > CACHE_TTL_SEC:
        return None
    try:
        return json.loads(payload)
    except Exception:
        return None


def _cache_put(query: str, results: list[dict]) -> None:
    _ensure_cache_table()
    qn = _norm_query(query)
    with sqlite3.connect(str(DB_PATH), timeout=10) as c:
        c.execute(
            "INSERT OR REPLACE INTO lit_cache (query_norm, results_json, ts) "
            "VALUES (?, ?, ?)",
            (qn, json.dumps(results), time.time()),
        )


def _norm_query(q: str) -> str:
    return re.sub(r"\s+", " ", (q or "").strip().lower())


# ---- HTTP ----

def _http_get(url: str, timeout: float = 15.0, accept_json: bool = False) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/json" if accept_json else "*/*",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


# ---- providers ----

def _search_semscholar(query: str, n: int) -> list[Paper]:
    """Semantic Scholar Graph API. Anonymous tier gets 429 quickly; we
    do one retry after a short sleep, then bail."""
    fields = "title,authors,year,abstract,externalIds,citationCount,url"
    url = (
        f"{SEMSCHOLAR_API}?query={urllib.parse.quote(query)}"
        f"&limit={n}&fields={fields}"
    )
    body = ""
    for attempt in range(2):
        try:
            body = _http_get(url, timeout=20.0, accept_json=True)
            break
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt == 0:
                time.sleep(2.5)
                continue
            return []
        except Exception:
            return []
    try:
        data = json.loads(body)
    except Exception:
        return []
    if "data" not in data:  # 429 returns {"message", "code"}
        return []
    out = []
    for item in data.get("data") or []:
        ext = item.get("externalIds") or {}
        out.append(Paper(
            title=(item.get("title") or "").strip(),
            authors=[a.get("name", "") for a in (item.get("authors") or [])],
            year=item.get("year"),
            abstract=(item.get("abstract") or "").strip(),
            doi=(ext.get("DOI") or "").strip(),
            arxiv_id=(ext.get("ArXiv") or "").strip(),
            citation_count=int(item.get("citationCount") or 0),
            source="semscholar",
            url=(item.get("url") or ""),
        ))
    return out


def _search_openalex(query: str, n: int) -> list[Paper]:
    # title_and_abstract.search filter is much sharper than the default
    # full-text 'search' parameter (which matches references too).
    url = (
        f"{OPENALEX_API}?filter=title_and_abstract.search:"
        f"{urllib.parse.quote(query)}"
        f"&per-page={n}&sort=cited_by_count:desc"
        f"&select=title,authorships,publication_year,"
        f"abstract_inverted_index,doi,ids,cited_by_count"
    )
    try:
        body = _http_get(url, timeout=20.0, accept_json=True)
        data = json.loads(body)
    except Exception:
        return []
    out = []
    for item in data.get("results") or []:
        # OpenAlex stores abstract as inverted index; reconstruct
        abstract = _reconstruct_abstract(item.get("abstract_inverted_index"))
        ids = item.get("ids") or {}
        arxiv_id = ""
        # Some OpenAlex records have arxiv URL in 'ids.arxiv'
        for key in ("arxiv", "openalex"):
            v = ids.get(key, "")
            m = re.search(r"arxiv\.org/abs/([\w./-]+)", v) or re.search(
                r"arxiv\.org/(\d{4}\.\d{4,5})", v
            )
            if m:
                arxiv_id = m.group(1)
                break
        doi = (item.get("doi") or "").replace("https://doi.org/", "").strip()
        out.append(Paper(
            title=(item.get("title") or "").strip(),
            authors=[
                (a.get("author") or {}).get("display_name", "")
                for a in (item.get("authorships") or [])
            ],
            year=item.get("publication_year"),
            abstract=abstract,
            doi=doi,
            arxiv_id=arxiv_id,
            citation_count=int(item.get("cited_by_count") or 0),
            source="openalex",
            url=(ids.get("openalex") or ""),
        ))
    return out


def _reconstruct_abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    # inverted index: {word: [positions...]}
    pos_map = {}
    for word, positions in inv.items():
        for p in positions:
            pos_map[p] = word
    if not pos_map:
        return ""
    return " ".join(pos_map[i] for i in sorted(pos_map.keys()))


def _search_inspire(query: str, n: int) -> list[Paper]:
    """INSPIRE-HEP: physics-specialised, free, no auth. Best for HEP/QFT."""
    url = (
        f"{INSPIRE_API}?q={urllib.parse.quote(query)}"
        f"&size={n}&sort=mostrecent"
        f"&fields=titles,authors,publication_info,abstracts,arxiv_eprints,dois,citation_count"
    )
    try:
        body = _http_get(url, timeout=20.0, accept_json=True)
        data = json.loads(body)
    except Exception:
        return []
    out = []
    for hit in (data.get("hits", {}).get("hits") or []):
        meta = hit.get("metadata", {}) or {}
        titles = meta.get("titles") or []
        title = (titles[0].get("title") if titles else "") or ""
        authors = [a.get("full_name", "") for a in (meta.get("authors") or [])]
        pub = meta.get("publication_info") or [{}]
        year = None
        if pub and "year" in pub[0]:
            try:
                year = int(pub[0]["year"])
            except Exception:
                year = None
        abstracts = meta.get("abstracts") or []
        abstract = (abstracts[0].get("value") if abstracts else "") or ""
        eprints = meta.get("arxiv_eprints") or []
        arxiv_id = (eprints[0].get("value") if eprints else "") or ""
        dois = meta.get("dois") or []
        doi = (dois[0].get("value") if dois else "") or ""
        citation_count = int(meta.get("citation_count") or 0)
        out.append(Paper(
            title=title.strip(),
            authors=authors,
            year=year,
            abstract=abstract.strip(),
            doi=doi,
            arxiv_id=arxiv_id,
            citation_count=citation_count,
            source="inspire",
            url=f"https://inspirehep.net/literature/{hit.get('id','')}",
        ))
    return out


def _search_arxiv(query: str, n: int) -> list[Paper]:
    q = urllib.parse.quote(f"all:{query}")
    url = f"{ARXIV_API}?search_query={q}&start=0&max_results={n}"
    try:
        body = _http_get(url, timeout=20.0)
    except Exception:
        return []
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return []
    out = []
    for entry in root.findall("atom:entry", ARXIV_NS):
        t = entry.find("atom:title", ARXIV_NS)
        s = entry.find("atom:summary", ARXIV_NS)
        p = entry.find("atom:published", ARXIV_NS)
        idel = entry.find("atom:id", ARXIV_NS)
        authors = [
            (a.find("atom:name", ARXIV_NS).text or "")
            for a in entry.findall("atom:author", ARXIV_NS)
        ]
        year = None
        if p is not None and p.text:
            m = re.match(r"(\d{4})", p.text)
            year = int(m.group(1)) if m else None
        arxiv_id = ""
        url_str = ""
        if idel is not None and idel.text:
            url_str = idel.text.strip()
            m = re.search(r"abs/([\w./-]+)", url_str)
            if m:
                arxiv_id = m.group(1)
        out.append(Paper(
            title=re.sub(r"\s+", " ", (t.text or "").strip()) if t is not None else "",
            authors=authors,
            year=year,
            abstract=re.sub(r"\s+", " ", (s.text or "").strip()) if s is not None else "",
            doi="",
            arxiv_id=arxiv_id,
            citation_count=0,
            source="arxiv",
            url=url_str,
        ))
    return out


def _search_europepmc(query: str, n: int) -> list[Paper]:
    """Europe PMC: biomedical / clinical literature gateway (PubMed + MEDLINE +
    PMC full text + preprints). Free, no auth. Fills the gap for medical /
    radiology / radiomics papers that arXiv+INSPIRE cannot cover."""
    url = (
        f"{EUROPEPMC_API}?query={urllib.parse.quote(query)}"
        f"&format=json&pageSize={n}&resultType=core"
    )
    try:
        body = _http_get(url, timeout=20.0, accept_json=True)
        data = json.loads(body)
    except Exception:
        return []
    out = []
    for item in ((data.get("resultList") or {}).get("result") or []):
        al = (item.get("authorList") or {}).get("author") or []
        if al:
            authors = [a.get("fullName", "") for a in al]
        else:
            authors = [s.strip() for s in (item.get("authorString") or "").split(",") if s.strip()]
        year = None
        try:
            year = int(item.get("pubYear")) if item.get("pubYear") else None
        except Exception:
            year = None
        src = item.get("source", "MED")
        eid = item.get("id", "")
        out.append(Paper(
            title=(item.get("title") or "").strip().rstrip("."),
            authors=authors,
            year=year,
            abstract=(item.get("abstractText") or "").strip(),
            doi=(item.get("doi") or "").strip(),
            arxiv_id="",
            citation_count=int(item.get("citedByCount") or 0),
            source="europepmc",
            url=(f"https://europepmc.org/article/{src}/{eid}" if eid else ""),
            pmid=(item.get("pmid") or "").strip(),
        ))
    return out


# ---- merge ----

def _merge_dedup(results: list[list[Paper]], limit: int) -> list[Paper]:
    """Merge results from multiple providers; dedup by DOI/arxiv/title.
    Score by sum of (citation_count + provider_weight); higher first."""
    weights = {"semscholar": 50, "europepmc": 45, "inspire": 40, "openalex": 30, "arxiv": 10}
    by_key: dict[str, Paper] = {}
    score: dict[str, int] = {}
    for src_results in results:
        for p in src_results:
            k = p.key()
            existing = by_key.get(k)
            if existing is None:
                by_key[k] = p
                score[k] = p.citation_count + weights.get(p.source, 0)
            else:
                # Merge fields — prefer non-empty values
                if not existing.abstract and p.abstract:
                    existing.abstract = p.abstract
                if not existing.doi and p.doi:
                    existing.doi = p.doi
                if not existing.arxiv_id and p.arxiv_id:
                    existing.arxiv_id = p.arxiv_id
                if p.citation_count > existing.citation_count:
                    existing.citation_count = p.citation_count
                score[k] += weights.get(p.source, 0)
    ranked = sorted(by_key.items(), key=lambda kv: -score[kv[0]])
    return [p for _, p in ranked[:limit]]


# ---- public API ----

def search_by_topic(query: str, n: int = 10, *, use_cache: bool = True) -> list[Paper]:
    """Forward prior-art search. Returns up to n deduplicated papers ranked
    by citation count + provider confidence."""
    if not query.strip():
        return []
    if use_cache:
        cached = _cache_get(query)
        if cached is not None:
            # tolerate schema drift in cached rows (e.g. older entries without pmid)
            fields = set(Paper.__dataclass_fields__)
            return [Paper(**{k: v for k, v in p.items() if k in fields}) for p in cached]
    per_source = max(n, 10)
    providers = [
        ("semscholar", lambda: _search_semscholar(query, per_source)),
        ("europepmc",  lambda: _search_europepmc(query, per_source)),
        ("inspire",    lambda: _search_inspire(query, per_source)),
        ("openalex",   lambda: _search_openalex(query, per_source)),
        ("arxiv",      lambda: _search_arxiv(query, per_source)),
    ]
    bundle: list[list[Paper]] = []
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {ex.submit(fn): name for name, fn in providers}
        for f in as_completed(futs):
            try:
                bundle.append(f.result())
            except Exception:
                bundle.append([])
    merged = _merge_dedup(bundle, n)
    if use_cache:
        _cache_put(query, [asdict(p) for p in merged])
    return merged


def format_for_prompt(papers: list[Paper], *, max_abstract_chars: int = 500) -> str:
    """Format retrieval results as a markdown block for LLM prompt injection."""
    if not papers:
        return "_No prior-art retrieved._"
    lines = []
    for i, p in enumerate(papers, 1):
        ids = []
        if p.arxiv_id:
            ids.append(f"arXiv:{p.arxiv_id}")
        if p.doi:
            ids.append(f"doi:{p.doi}")
        if p.pmid:
            ids.append(f"PMID:{p.pmid}")
        idstr = " · ".join(ids) if ids else ""
        authors = ", ".join(p.authors[:4])
        if len(p.authors) > 4:
            authors += " et al."
        header = f"**[{i}] {p.title}** ({p.year or '?'}) — {authors}"
        if idstr:
            header += f"  \n    {idstr} · {p.citation_count} cites · via {p.source}"
        else:
            header += f"  \n    {p.citation_count} cites · via {p.source}"
        abstract = (p.abstract or "").strip()
        if abstract:
            if len(abstract) > max_abstract_chars:
                abstract = abstract[:max_abstract_chars].rsplit(" ", 1)[0] + "…"
            header += f"\n    > {abstract}"
        lines.append(header)
    return "\n\n".join(lines)
