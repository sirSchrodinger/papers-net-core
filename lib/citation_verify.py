"""Citation verification — programmatic ref check against arXiv, CrossRef, INSPIRE-HEP.

Defends against LLM citation hallucination, which cross-family text-verification
does NOT catch (correlated training-data errors). On 3 May 2026 a paper produced
by papers-net had 5 of 9 references seriously flawed (2 fabricated, 1 scale-
mismatch, 1 numerical misquote, 1 unpublished self-cite). This module is the
fix.

Usage:
    from lib.citation_verify import verify_bibfile
    report = verify_bibfile("/path/to/refs.bib")
    print(report)

The module hits arXiv first (most reliable for new physics work), CrossRef
next (DOI-based, broad), then INSPIRE-HEP (physics-specialized). A citation
is "verified" iff at least one source returns a match on (title fuzzy + lead-
author surname). Otherwise it is flagged "unverified — likely fabricated or
mis-spelled".
"""
from __future__ import annotations

import json
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

ARXIV_API = "http://export.arxiv.org/api/query"
CROSSREF_API = "https://api.crossref.org/works"
INSPIRE_API = "https://inspirehep.net/api/literature"
EUROPEPMC_API = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
EUROPEPMC_DByID = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
USER_AGENT = "papers-net-citation-verify/1.0 (<operator-email>)"

ARXIV_NS = {"atom": "http://www.w3.org/2005/Atom"}


@dataclass
class CitationEntry:
    key: str
    raw: str
    title: str = ""
    authors: list = field(default_factory=list)
    year: Optional[str] = None
    journal: Optional[str] = None
    volume: Optional[str] = None
    pages: Optional[str] = None
    doi: Optional[str] = None
    arxiv_id: Optional[str] = None
    note: Optional[str] = None


@dataclass
class VerifyResult:
    key: str
    verified: bool
    source: Optional[str] = None              # "arxiv" | "crossref" | "inspire"
    matched_title: Optional[str] = None
    matched_authors: list = field(default_factory=list)
    matched_year: Optional[str] = None
    matched_id: Optional[str] = None          # arxiv id / DOI / inspire recid
    notes: list = field(default_factory=list)


# ---- bib parsing ----

def parse_bibfile(path: str) -> list[CitationEntry]:
    """Light-weight bibtex parser. Handles @article/@book/@inproceedings/etc.
    Not a full bibtex parser — enough for hand-written refs.bib files."""
    text = Path(path).read_text()
    entries = []
    for m in re.finditer(r"@(\w+)\s*\{\s*([^,\s]+)\s*,(.*?)^\}", text,
                         re.DOTALL | re.MULTILINE):
        kind, key, body = m.group(1), m.group(2), m.group(3)
        if kind.lower() in ("string", "preamble", "comment"):
            continue
        e = CitationEntry(key=key, raw=m.group(0))
        for fm in re.finditer(r"(\w+)\s*=\s*[\"\{]([^\}\"]*)[\"\}]", body):
            field_name, val = fm.group(1).lower(), fm.group(2).strip()
            val = re.sub(r"\s+", " ", val).replace("--", "-")
            if field_name == "title":
                e.title = val.strip("{} ")
            elif field_name == "author":
                # split "X and Y and Z"
                e.authors = [a.strip() for a in re.split(r"\s+and\s+", val)]
            elif field_name == "year":
                e.year = val
            elif field_name == "journal":
                e.journal = val
            elif field_name == "volume":
                e.volume = val
            elif field_name == "pages":
                e.pages = val
            elif field_name == "doi":
                e.doi = val
            elif field_name == "eprint" or field_name == "arxiv":
                e.arxiv_id = val
            elif field_name == "note":
                e.note = val
        # extract arxiv id from journal field if present
        if not e.arxiv_id:
            am = re.search(r"arXiv:([\d.\w/-]+)", e.raw)
            if am:
                e.arxiv_id = am.group(1)
        entries.append(e)
    return entries


def parse_thebibliography(path: str) -> list[CitationEntry]:
    return parse_thebibliography_text(Path(path).read_text())


def parse_thebibliography_text(text: str) -> list[CitationEntry]:
    """Parse \\bibitem{key}...\\bibitem{...} from a string. Accepts either a
    full .tex with \\begin{thebibliography} block, or a bare list of
    \\bibitem entries (worker output may not be wrapped)."""
    m = re.search(r"\\begin\{thebibliography\}.*?\\end\{thebibliography\}",
                  text, re.DOTALL)
    if m:
        body = m.group(0)
    elif "\\bibitem{" in text:
        body = "\\begin{thebibliography}{99}\n" + text + "\n\\end{thebibliography}"
    else:
        return []
    entries = []
    items = re.findall(r"\\bibitem\{([^}]+)\}(.*?)(?=\\bibitem\{|\\end\{thebibliography\})",
                       body, re.DOTALL)
    for key, raw in items:
        e = CitationEntry(key=key, raw=raw.strip())
        # very loose extraction
        # title in \emph{...}
        tm = re.search(r"\\emph\{([^}]+)\}", raw)
        if tm:
            e.title = tm.group(1).strip()
        # authors are usually before \emph{}
        if tm:
            pre = raw[:tm.start()]
            pre = re.sub(r"\\\\", "", pre).strip().rstrip(",")
            # split on " and "
            e.authors = [a.strip() for a in re.split(r"\s+and\s+|,\s*and\s+", pre) if a.strip()]
        # year (4-digit)
        ym = re.search(r"\((\d{4})\)", raw)
        if ym:
            e.year = ym.group(1)
        # arxiv (covers new format 2304.05551, old format gr-qc/0306074, hep-th/9901001)
        am = re.search(r"arXiv:\s*([a-zA-Z\-]+/\d+|\d{4}\.\d{4,5})", raw)
        if am:
            e.arxiv_id = am.group(1)
        # DOI
        dm = re.search(r"doi[:\s]*(10\.\d+/[\w.-]+)", raw, re.I)
        if dm:
            e.doi = dm.group(1)
        entries.append(e)
    return entries


# ---- providers ----

def _http_get(url: str, accept_json: bool = False, timeout: float = 15.0) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/json" if accept_json else "*/*",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def _clean_tex(s: str) -> str:
    """Strip TeX artifacts: non-breaking ~, accents, backslash commands, braces."""
    # Unwrap accent macros: \"a -> a, \'e -> e, \v{c} -> c, \u{g} -> g
    s = re.sub(r"\\[\"'`^~v.=]\{?([a-zA-Z])\}?", r"\1", s)
    s = re.sub(r"\\[uvHrcdb]\{?([a-zA-Z])\}?", r"\1", s)
    # Unwrap remaining \cmd or \cmd{...}
    s = re.sub(r"\\[a-zA-Z]+\{?|\}", "", s)
    s = s.replace("~", " ").replace("\\", "")
    return s.strip(" .,")


def _surname(author: str) -> str:
    # Strip "et al."
    a = _clean_tex(author)
    a = re.sub(r"\bet\s*al\.?\s*$", "", a, flags=re.I).strip(" .,")
    # "Hu, Wayne" -> "Hu"
    if "," in a:
        # but if comma separates multiple authors ("W. Hu, R. Barkana"),
        # take the first author's surname (the part before the first comma)
        first = a.split(",")[0].strip(" .")
        # if first part has multiple tokens, take last (surname after initials)
        toks = first.split()
        return toks[-1].strip(" .") if toks else first
    parts = a.split()
    return parts[-1].strip(" .") if parts else a


def _ascii_fold(s: str) -> str:
    """Strip diacritics: 'Brännlund' -> 'Brannlund', 'Cvetič' -> 'Cvetic'."""
    return "".join(c for c in unicodedata.normalize("NFD", s)
                   if unicodedata.category(c) != "Mn")


def _norm_title(t: str) -> str:
    t = _ascii_fold(t)
    t = re.sub(r"[\\{}\$]", "", t).lower()
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _title_match(a: str, b: str, threshold: float = 0.55) -> bool:
    """Token-Jaccard-similarity match (loose)."""
    aset = set(_norm_title(a).split())
    bset = set(_norm_title(b).split())
    if not aset or not bset:
        return False
    return len(aset & bset) / max(len(aset), len(bset)) >= threshold


def _search_arxiv_fuzzy(entry: CitationEntry, max_results: int) -> str:
    """Build the fuzzy-search URL using all:tokens + au:surname."""
    title_q = _norm_title(entry.title)
    surname = _surname(entry.authors[0]) if entry.authors else ""
    title_tokens = [t for t in title_q.split() if len(t) >= 4][:5]
    all_q = "+AND+".join(f"all:{t}" for t in title_tokens)
    if surname:
        all_q += f"+AND+au:{_clean_tex(surname).split()[-1]}"
    return f"{ARXIV_API}?search_query={all_q}&max_results={max_results}"


def search_arxiv(entry: CitationEntry, max_results: int = 5) -> list[dict]:
    """Search arXiv: try arxiv_id direct lookup first, fall back to fuzzy search.
    Old-format IDs (gr-qc/0306074) sometimes fail in id_list query; fall back."""
    if not entry.title and not entry.arxiv_id:
        return []
    urls = []
    if entry.arxiv_id:
        aid = entry.arxiv_id.strip(" .,vV")
        aid = re.sub(r"v\d+$", "", aid)
        # urllib.parse.quote with safe='/' keeps the slash for old IDs
        urls.append(f"{ARXIV_API}?id_list={urllib.parse.quote(aid, safe='/')}")
    if entry.title:
        urls.append(_search_arxiv_fuzzy(entry, max_results))
    out = []
    for url in urls:
        try:
            body = _http_get(url)
        except Exception as e:
            out.append({"_error": str(e)})
            continue
        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            continue
        for ent in root.findall("atom:entry", ARXIV_NS):
            t_el = ent.find("atom:title", ARXIV_NS)
            p_el = ent.find("atom:published", ARXIV_NS)
            id_el = ent.find("atom:id", ARXIV_NS)
            if t_el is None or id_el is None:
                continue
            authors = [a.find("atom:name", ARXIV_NS).text or ""
                       for a in ent.findall("atom:author", ARXIV_NS)]
            out.append({
                "title": (t_el.text or "").strip(),
                "authors": authors,
                "year": (p_el.text or "")[:4] if p_el is not None else None,
                "arxiv_id": id_el.text.rsplit("/", 1)[-1].rsplit("v", 1)[0],
            })
        if out and any(not x.get("_error") for x in out):
            break  # got hits from one URL, don't double-query
    return out


def search_crossref(entry: CitationEntry, max_results: int = 5) -> list[dict]:
    if not entry.title:
        return []
    parts = [f"query.title={urllib.parse.quote(entry.title)}"]
    if entry.authors:
        parts.append(f"query.author={urllib.parse.quote(_surname(entry.authors[0]))}")
    parts.append(f"rows={max_results}")
    url = f"{CROSSREF_API}?{'&'.join(parts)}"
    try:
        body = _http_get(url, accept_json=True)
        data = json.loads(body)
    except Exception as e:
        return [{"_error": str(e)}]
    items = (data.get("message") or {}).get("items") or []
    out = []
    for it in items:
        title_list = it.get("title") or [""]
        authors_list = it.get("author") or []
        authors = [(f'{a.get("given","")} {a.get("family","")}'.strip()) for a in authors_list]
        year = None
        for k in ("published-print", "published-online", "issued"):
            d = it.get(k) or {}
            dp = (d.get("date-parts") or [[None]])[0]
            if dp and dp[0]:
                year = str(dp[0])
                break
        out.append({
            "title": title_list[0] if title_list else "",
            "authors": authors,
            "year": year,
            "doi": it.get("DOI"),
            "container": (it.get("container-title") or [None])[0],
            "volume": it.get("volume"),
            "page": it.get("page"),
        })
    return out


def search_inspire(entry: CitationEntry, max_results: int = 5) -> list[dict]:
    if not entry.title:
        return []
    q_parts = [f'title:"{entry.title[:80]}"']
    if entry.authors:
        q_parts.append(f"author:{_surname(entry.authors[0])}")
    q = " and ".join(q_parts)
    url = f"{INSPIRE_API}?q={urllib.parse.quote(q)}&size={max_results}&format=json"
    try:
        body = _http_get(url, accept_json=True)
        data = json.loads(body)
    except Exception as e:
        return [{"_error": str(e)}]
    out = []
    for hit in (data.get("hits", {}).get("hits") or []):
        meta = hit.get("metadata") or {}
        titles = meta.get("titles") or []
        authors = [a.get("full_name", "") for a in (meta.get("authors") or [])]
        year = None
        pubs = meta.get("publication_info") or []
        for p in pubs:
            if p.get("year"):
                year = str(p["year"])
                break
        if not year and meta.get("preprint_date"):
            year = (meta.get("preprint_date") or "")[:4]
        out.append({
            "title": titles[0]["title"] if titles else "",
            "authors": authors,
            "year": year,
            "recid": hit.get("id"),
            "arxiv": (meta.get("arxiv_eprints") or [{}])[0].get("value"),
        })
    return out


# ---- inline reference extraction & verification ----

# Modern arXiv: 1806.02367 / 2306.12345 / 2306.12345v3
_ARXIV_NEW_RE = re.compile(
    r'\barXiv\s*[:\s]\s*(\d{4}\.\d{4,5})(?:v\d+)?\b', re.IGNORECASE
)
# Old arXiv: hep-ph/9712403 / gr-qc/0306074
_ARXIV_OLD_RE = re.compile(
    r'\barXiv\s*[:\s]\s*([a-z\-]+/\d{7})(?:v\d+)?\b', re.IGNORECASE
)
# DOI: prefix is REQUIRED to avoid false positives like "version 10.4.1".
# Accepts "doi:10.X/...", "DOI 10.X/...", "https://doi.org/10.X/...".
_DOI_RE = re.compile(
    r'(?:\bdoi\s*[:\s]\s*|https?://(?:dx\.)?doi\.org/)'
    r'(10\.\d{4,9}/[\w._\-:();/<>]+)', re.IGNORECASE
)


def search_europepmc(entry: CitationEntry, max_results: int = 5) -> list[dict]:
    """Europe PMC title+author search — biomedical/clinical literature (PubMed,
    MEDLINE, PMC). The verification analogue of lit_search's biomedical source."""
    if not entry.title:
        return []
    q = f'TITLE:"{entry.title[:90]}"'
    if entry.authors:
        q += f' AND AUTH:"{_surname(entry.authors[0])}"'
    url = (f"{EUROPEPMC_API}?query={urllib.parse.quote(q)}"
           f"&format=json&pageSize={max_results}&resultType=lite")
    try:
        body = _http_get(url, accept_json=True)
        data = json.loads(body)
    except Exception as e:
        return [{"_error": str(e)}]
    out = []
    for it in ((data.get("resultList") or {}).get("result") or []):
        out.append({
            "title": (it.get("title") or "").strip().rstrip("."),
            "authors": [s.strip() for s in (it.get("authorString") or "").split(",") if s.strip()],
            "year": it.get("pubYear"),
            "doi": it.get("doi"),
            "pmid": it.get("pmid"),
        })
    return out


def verify_pmid(pmid: str, timeout: float = 15.0) -> bool:
    """Europe PMC direct lookup of a PMID. True iff a record exists."""
    pmid = re.sub(r"\D", "", pmid or "")
    if not pmid:
        return False
    url = (f"{EUROPEPMC_API}?query=EXT_ID:{pmid}%20AND%20SRC:MED"
           f"&format=json&pageSize=1&resultType=lite")
    try:
        body = _http_get(url, accept_json=True, timeout=timeout)
        data = json.loads(body)
    except Exception:
        return False
    return int((data.get("hitCount") or 0)) > 0


def extract_inline_refs(text: str) -> list[dict]:
    """Pull every arXiv ID and DOI mentioned anywhere in `text`. Returns
    a list of {kind, value, span_start, span_end} dicts, deduplicated by
    (kind, value)."""
    if not text:
        return []
    refs: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for m in _ARXIV_NEW_RE.finditer(text):
        v = m.group(1)
        if ("arxiv", v) in seen:
            continue
        seen.add(("arxiv", v))
        refs.append({"kind": "arxiv", "value": v, "span": m.span()})
    for m in _ARXIV_OLD_RE.finditer(text):
        v = m.group(1)
        if ("arxiv", v) in seen:
            continue
        seen.add(("arxiv", v))
        refs.append({"kind": "arxiv", "value": v, "span": m.span()})
    for m in _DOI_RE.finditer(text):
        v = m.group(1).rstrip(").,;").lower()
        if ("doi", v) in seen:
            continue
        seen.add(("doi", v))
        refs.append({"kind": "doi", "value": v, "span": m.span()})
    return refs


def verify_arxiv_id(arxiv_id: str, timeout: float = 15.0) -> bool:
    """Direct arXiv ID lookup. True iff the API returns at least one entry."""
    aid = arxiv_id.strip(" .,vV")
    aid = re.sub(r"v\d+$", "", aid)
    url = f"{ARXIV_API}?id_list={urllib.parse.quote(aid, safe='/')}"
    try:
        body = _http_get(url, timeout=timeout)
        root = ET.fromstring(body)
    except Exception:
        return False
    return root.find("atom:entry", ARXIV_NS) is not None


def verify_doi(doi: str, timeout: float = 15.0) -> bool:
    """CrossRef direct lookup of a DOI. True iff the work record exists."""
    url = f"{CROSSREF_API}/{urllib.parse.quote(doi, safe='/')}"
    try:
        body = _http_get(url, timeout=timeout, accept_json=True)
        data = json.loads(body)
    except Exception:
        return False
    return bool((data or {}).get("message", {}).get("DOI"))


def verify_inline_refs(text: str, sleep_between: float = 0.25) -> dict:
    """Extract every arXiv/DOI from text and check each via the source API.
    Returns {refs: [...], verified: [...], hallucinated: [...]} so callers
    can gate on hallucination count."""
    refs = extract_inline_refs(text)
    verified: list[dict] = []
    hallucinated: list[dict] = []
    for r in refs:
        if r["kind"] == "arxiv":
            ok = verify_arxiv_id(r["value"])
        elif r["kind"] == "doi":
            ok = verify_doi(r["value"])
        else:
            continue
        rec = dict(r)
        rec["verified"] = ok
        (verified if ok else hallucinated).append(rec)
        time.sleep(sleep_between)
    return {
        "refs": refs,
        "verified": verified,
        "hallucinated": hallucinated,
    }


# ---- the main verifier ----

def verify_entry(entry: CitationEntry, sleep_between: float = 0.4) -> VerifyResult:
    """Run arXiv -> CrossRef -> INSPIRE in order; return first solid match."""
    res = VerifyResult(key=entry.key, verified=False)
    if not entry.title or not entry.authors:
        res.notes.append("missing title or authors in bib entry")
        return res
    surname = _surname(entry.authors[0])

    # 1. arXiv
    cands = search_arxiv(entry)
    for c in cands:
        if "_error" in c: continue
        if _title_match(entry.title, c["title"]):
            ca = _ascii_fold(" ".join(c["authors"]).lower())
            if _ascii_fold(surname.lower()) in ca:
                res.verified = True
                res.source = "arxiv"
                res.matched_title = c["title"]
                res.matched_authors = c["authors"]
                res.matched_year = c["year"]
                res.matched_id = c["arxiv_id"]
                if entry.year and c["year"] and abs(int(entry.year) - int(c["year"])) > 1:
                    res.notes.append(f"year mismatch: bib={entry.year} arxiv={c['year']}")
                return res
    time.sleep(sleep_between)

    # 2. CrossRef
    cands = search_crossref(entry)
    for c in cands:
        if "_error" in c: continue
        if _title_match(entry.title, c["title"]):
            ca = _ascii_fold(" ".join(c["authors"]).lower())
            if _ascii_fold(surname.lower()) in ca:
                res.verified = True
                res.source = "crossref"
                res.matched_title = c["title"]
                res.matched_authors = c["authors"]
                res.matched_year = c["year"]
                res.matched_id = c.get("doi")
                if entry.year and c["year"] and abs(int(entry.year) - int(c["year"])) > 1:
                    res.notes.append(f"year mismatch: bib={entry.year} crossref={c['year']}")
                if entry.volume and c.get("volume") and entry.volume != c["volume"]:
                    res.notes.append(f"volume mismatch: bib={entry.volume} crossref={c['volume']}")
                return res
    time.sleep(sleep_between)

    # 3. Europe PMC (biomedical / clinical journals)
    cands = search_europepmc(entry)
    for c in cands:
        if "_error" in c: continue
        if _title_match(entry.title, c["title"]):
            ca = _ascii_fold(" ".join(c["authors"]).lower())
            if _ascii_fold(surname.lower()) in ca:
                res.verified = True
                res.source = "europepmc"
                res.matched_title = c["title"]
                res.matched_authors = c["authors"]
                res.matched_year = c["year"]
                res.matched_id = (c.get("doi") or (f"PMID:{c['pmid']}" if c.get("pmid") else None))
                if entry.year and c["year"] and abs(int(entry.year) - int(c["year"])) > 1:
                    res.notes.append(f"year mismatch: bib={entry.year} europepmc={c['year']}")
                return res
    time.sleep(sleep_between)

    # 4. INSPIRE-HEP
    cands = search_inspire(entry)
    for c in cands:
        if "_error" in c: continue
        if _title_match(entry.title, c["title"]):
            ca = _ascii_fold(" ".join(c["authors"]).lower())
            if _ascii_fold(surname.lower()) in ca:
                res.verified = True
                res.source = "inspire"
                res.matched_title = c["title"]
                res.matched_authors = c["authors"]
                res.matched_year = c["year"]
                res.matched_id = str(c.get("recid"))
                return res

    res.notes.append("no match (title+author) in arXiv/CrossRef/Europe PMC/INSPIRE — possible fabrication or typo")
    return res


def verify_bibfile(path: str, sleep: float = 0.4) -> dict:
    """Verify all entries in a .bib file (or a .tex with thebibliography)."""
    path = str(path)
    if path.endswith(".bib"):
        entries = parse_bibfile(path)
    else:
        entries = parse_thebibliography(path)
    results = [verify_entry(e, sleep_between=sleep) for e in entries]
    return {
        "path": path,
        "n_total": len(entries),
        "n_verified": sum(1 for r in results if r.verified),
        "n_unverified": sum(1 for r in results if not r.verified),
        "results": [
            {
                "key": r.key,
                "verified": r.verified,
                "source": r.source,
                "matched_title": r.matched_title,
                "matched_year": r.matched_year,
                "matched_id": r.matched_id,
                "notes": r.notes,
            } for r in results
        ],
    }


def _extract_cite_contexts(tex_text: str, max_chars: int = 600) -> list[dict]:
    """Find every \\cite{a,b,c} in tex_text. For each cite key, return the
    surrounding sentence (the 'claim' the cite is attached to).

    A 'claim' here is the contiguous span ending at the cite that begins at
    the previous sentence boundary (`. ` / `.\\n` / `\\par`). Capped at
    max_chars so the jury prompt stays small.
    """
    out: list[dict] = []
    # \cite, \citep, \citet, \citeyear etc.
    pattern = re.compile(r"\\cite[a-z]*\*?\{([^}]+)\}")
    for m in pattern.finditer(tex_text):
        keys_blob = m.group(1)
        # one cite macro can list multiple keys: \cite{a,b,c}
        keys = [k.strip() for k in keys_blob.split(",") if k.strip()]
        # walk back from m.start() to find the previous sentence boundary
        start = m.start()
        lo = max(0, start - max_chars)
        prefix = tex_text[lo:start]
        # split on a sentence break (period followed by space or newline)
        parts = re.split(r"(?<=[.!?])\s+(?=[A-Z\\\(])", prefix)
        claim = (parts[-1] if parts else prefix).strip()
        if not claim:
            claim = prefix.strip()
        for k in keys:
            out.append({
                "key": k,
                "claim": claim,
                "char_offset": start,
            })
    return out


def verify_attributions(
    tex_path: str,
    bib_path: str | None = None,
    *,
    max_jury_calls: int = 0,
    log=print,
) -> dict:
    """Two-stage citation verify:
      1. PROGRAMMATIC — every cite key in .tex resolved against arXiv /
         CrossRef / INSPIRE. (Existing logic.)
      2. SEMANTIC (jury) — for each verified-but-load-bearing cite, ask the
         3-judge PoLL panel: "does the cited paper actually support the
         claim it is attached to?" (lib.jury.cite_supports_claim).

    Stage 2 is opt-in via `max_jury_calls > 0` so this stays cheap by default.
    Set max_jury_calls=N to gate at most N jury invocations, prioritising the
    cites that appear most often in the paper (load-bearing).

    OpenScholar (Asai et al. arXiv:2411.14199) reports GPT-4o citation
    hallucination at %78-90 even when the cited paper exists; this stage 2
    is what catches that failure mode.

    Returns: {
      'tex_path', 'bib_path', 'programmatic': <verify_bibfile-style report>,
      'attributions': [{key, claim, jury_verdict, jury_confidence,
                        jury_tally, jury_cost_usd}, ...],
      'n_jury_calls', 'jury_cost_usd_total'
    }
    """
    from . import jury as _jury
    from pathlib import Path as _P

    tex_text = _P(tex_path).read_text()
    contexts = _extract_cite_contexts(tex_text)

    # Programmatic stage — uses .bib if given, else parses thebibliography
    # from the tex itself.
    if bib_path:
        prog_report = verify_bibfile(bib_path)
    else:
        prog_report = verify_bibfile(tex_path)
    prog_by_key = {r["key"]: r for r in prog_report["results"]}

    # Build entry lookup for jury prompt (so jury sees the bibtex blob)
    if bib_path:
        bib_entries = parse_bibfile(bib_path)
    else:
        bib_entries = parse_thebibliography_text(tex_text)
    entry_by_key = {e.key: e for e in bib_entries}

    # Frequency: cite keys that appear N>1 times are more load-bearing
    from collections import Counter
    freq = Counter(c["key"] for c in contexts)

    # Limit jury invocations: prioritise (1) verified-by-programmatic, (2) most
    # frequent. We could also include unverified but jury can't help when the
    # paper doesn't exist; programmatic verdict is dispositive.
    seen_keys: set[str] = set()
    jury_targets: list[dict] = []
    for c in sorted(contexts, key=lambda x: -freq[x["key"]]):
        if c["key"] in seen_keys:
            continue  # one jury vote per (key, paper); first claim wins
        seen_keys.add(c["key"])
        prog = prog_by_key.get(c["key"])
        if not prog or not prog["verified"]:
            continue  # programmatic failure already settles this cite
        jury_targets.append(c)
        if max_jury_calls and len(jury_targets) >= max_jury_calls:
            break

    attributions: list[dict] = []
    cost_total = 0.0
    for c in jury_targets:
        entry = entry_by_key.get(c["key"])
        if not entry:
            continue
        log(f"[cite-jury] voting on {c['key']!r}")
        jr = _jury.cite_supports_claim(
            claim=c["claim"], citation_text=entry.raw,
            cite_key=c["key"], paper="", log=log,
        )
        cost_total += jr.cost_usd_total
        attributions.append({
            "key": c["key"],
            "claim": c["claim"][:300],
            "jury_verdict": jr.verdict,
            "jury_confidence": jr.confidence,
            "jury_tally": jr.tally,
            "jury_cost_usd": round(jr.cost_usd_total, 4),
            "frequency": freq[c["key"]],
            "elapsed_sec": round(jr.elapsed_sec, 1),
        })

    return {
        "tex_path": str(tex_path),
        "bib_path": str(bib_path) if bib_path else None,
        "programmatic": prog_report,
        "attributions": attributions,
        "n_jury_calls": len(attributions),
        "jury_cost_usd_total": round(cost_total, 4),
    }


def render_report(report: dict) -> str:
    lines = [f"# citation-verify report: {report['path']}"]
    lines.append(f"  total: {report['n_total']}  ✓ verified: {report['n_verified']}  ✗ unverified: {report['n_unverified']}")
    lines.append("")
    for r in report["results"]:
        mark = "✓" if r["verified"] else "✗"
        src = f" [{r['source']}]" if r["source"] else ""
        notes = " — " + "; ".join(r["notes"]) if r["notes"] else ""
        title = (r["matched_title"] or "")[:70]
        lines.append(f"  {mark} {r['key']:35s}{src}  {title}{notes}")
    return "\n".join(lines)


# ---- CLI ----

def main(argv=None):
    argv = argv or sys.argv[1:]
    if not argv or "-h" in argv or "--help" in argv:
        print(__doc__)
        print("\nUsage: python -m lib.citation_verify <path-to-refs.bib | path-to-paper.tex>")
        return 1
    path = argv[0]
    report = verify_bibfile(path)
    print(render_report(report))
    out_json = Path(path).with_suffix(".verify.json")
    out_json.write_text(json.dumps(report, indent=2))
    print(f"\nFull JSON: {out_json}")
    return 0 if report["n_unverified"] == 0 else 2


# ---- additive: URL/DOI liveness classification (15 Jun 2026) ----
# Complements the metadata-match verify_entry() with a cheap resolve-check: a DOI
# or arXiv id that does not resolve is a strong fabrication signal (the 3-May
# failure had refs that "matched" loosely but did not exist). Additive — does not
# change verify_entry(); call classify_reference_liveness() in a follow-up gate.

def _url_alive(url: str, timeout: float = 8.0) -> bool:
    """True iff the URL resolves with HTTP status < 400 (HEAD, GET fallback)."""
    import urllib.error
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(url, method=method,
                                         headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return getattr(r, "status", 200) < 400
        except urllib.error.HTTPError as e:
            if e.code in (403, 405) and method == "HEAD":
                continue  # some hosts block HEAD; retry with GET
            return e.code < 400
        except Exception:
            if method == "GET":
                return False
            continue
    return False


def classify_reference_liveness(entry: "CitationEntry") -> dict:
    """Classify a citation's liveness from its DOI / arXiv id (additive).
    status: LIVE (an id resolves), LIKELY_HALLUCINATED (had ids, none resolve),
    or UNKNOWN (no id to check)."""
    checks = []
    if entry.doi:
        checks.append(("doi", _url_alive(f"https://doi.org/{entry.doi.strip()}")))
    if entry.arxiv_id:
        checks.append(("arxiv", _url_alive(f"https://arxiv.org/abs/{entry.arxiv_id.strip()}")))
    if not checks:
        return {"key": entry.key, "status": "UNKNOWN", "reason": "no DOI/arXiv id"}
    if any(ok for _, ok in checks):
        return {"key": entry.key, "status": "LIVE", "checked": checks}
    return {"key": entry.key, "status": "LIKELY_HALLUCINATED", "checked": checks}


if __name__ == "__main__":
    sys.exit(main())
