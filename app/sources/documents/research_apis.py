"""Direct public academic and scientific research repository API adapters."""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from urllib.parse import quote

from app.core.phone_parser import ParsedPhone
from app.schemas.result import SourceOutcome
from app.sources.base import (
    BaseSourceAdapter,
    ExecutionContext,
    RawSourceHit,
    SourceExecutionResult,
)
from app.utils.http_client import (
    classify_exception,
    fetch_with_retry,
    outcome_to_source_status,
    sanitize_message,
)
from app.utils.normalization import clean_snippet

_ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}


def _search_term_for_academic(phone: ParsedPhone) -> str:
    """Use unquoted phrase for free-text keywords, quoted for exact phone numbers."""
    if phone.info.region_code == "KW":
        return phone.national
    return f'"{phone.national}"'


class ArxivAdapter(BaseSourceAdapter):
    """Searches scientific preprints via official export.arxiv.org Atom API."""

    _ENDPOINT = "https://export.arxiv.org/api/query"

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        raw_term = phone.national
        query = f'all:"{raw_term}"' if phone.info.region_code != "KW" else f"all:{raw_term}"

        res = await fetch_with_retry(
            ctx.client,
            "GET",
            self._ENDPOINT,
            source_id=self.source_id,
            provider_config_status="public_endpoint",
            params={"search_query": query, "start": 0, "max_results": 8},
            headers={"User-Agent": ctx.settings.user_agent},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="export.arxiv.org",
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        if res.outcome is not None:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=res.outcome,
                error_message=res.error_message,
                updated_status=outcome_to_source_status(res.outcome),
                duration_ms=elapsed_ms,
                diagnostics=res.diagnostics,
            )

        assert res.response is not None
        try:
            root = ET.fromstring(res.response.text)
        except Exception as exc:
            outcome = classify_exception(exc)
            msg = sanitize_message(f"arXiv XML parse error: {exc}")
            res.diagnostics.exception_class = type(exc).__name__
            res.diagnostics.sanitized_error_message = msg
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=outcome,
                error_message=msg,
                updated_status=outcome_to_source_status(outcome),
                duration_ms=elapsed_ms,
                diagnostics=res.diagnostics,
            )

        hits: list[RawSourceHit] = []
        for entry in root.findall("a:entry", _ATOM_NS):
            link = (entry.findtext("a:id", default="", namespaces=_ATOM_NS) or "").strip()
            if not link:
                continue
            title = clean_snippet(entry.findtext("a:title", default="arXiv Preprint", namespaces=_ATOM_NS), 180)
            summary = clean_snippet(entry.findtext("a:summary", default="", namespaces=_ATOM_NS), 360)
            authors = [
                a.findtext("a:name", default="", namespaces=_ATOM_NS).strip()
                for a in entry.findall("a:author", _ATOM_NS)[:3]
            ]
            author_prefix = f"Authors: {', '.join(a for a in authors if a)} — " if any(authors) else ""
            hits.append(
                RawSourceHit(
                    source_id=self.source_id,
                    source_name=self.source_name,
                    url=link,
                    title=title,
                    snippet=clean_snippet(f"{author_prefix}{summary}"),
                    category=self.category,
                    query_used=query,
                )
            )

        outcome = SourceOutcome.AVAILABLE if hits else SourceOutcome.NO_RESULTS
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=outcome,
            hits=hits,
            updated_status=outcome_to_source_status(outcome),
            duration_ms=elapsed_ms,
            diagnostics=res.diagnostics,
        )


class EuropePMCAdapter(BaseSourceAdapter):
    """Searches life-sciences & research publications via EBI Europe PMC REST API."""

    _ENDPOINT = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        query = _search_term_for_academic(phone)

        res = await fetch_with_retry(
            ctx.client,
            "GET",
            self._ENDPOINT,
            source_id=self.source_id,
            provider_config_status="public_endpoint",
            params={"query": query, "format": "json", "pageSize": 8, "resultType": "lite"},
            headers={"User-Agent": ctx.settings.user_agent},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="www.ebi.ac.uk",
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        if res.outcome is not None:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=res.outcome,
                error_message=res.error_message,
                updated_status=outcome_to_source_status(res.outcome),
                duration_ms=elapsed_ms,
                diagnostics=res.diagnostics,
            )

        assert res.response is not None
        try:
            items = ((res.response.json().get("resultList") or {}).get("result")) or []
        except Exception as exc:
            outcome = classify_exception(exc)
            msg = sanitize_message(f"Europe PMC invalid JSON: {exc}")
            res.diagnostics.exception_class = type(exc).__name__
            res.diagnostics.sanitized_error_message = msg
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=outcome,
                error_message=msg,
                updated_status=outcome_to_source_status(outcome),
                duration_ms=elapsed_ms,
                diagnostics=res.diagnostics,
            )

        hits: list[RawSourceHit] = []
        for item in items:
            rid = item.get("id")
            src = item.get("source") or "MED"
            if not rid:
                continue
            url = f"https://europepmc.org/article/{src}/{rid}"
            title = clean_snippet(item.get("title") or f"Europe PMC {rid}", 180)
            authors = item.get("authorString") or ""
            year = item.get("pubYear") or ""
            journal = item.get("journalTitle") or ""
            snippet = clean_snippet(f"{authors} ({year}) {journal}".strip())
            hits.append(
                RawSourceHit(
                    source_id=self.source_id,
                    source_name=self.source_name,
                    url=url,
                    title=title,
                    snippet=snippet,
                    category=self.category,
                    query_used=query,
                )
            )

        outcome = SourceOutcome.AVAILABLE if hits else SourceOutcome.NO_RESULTS
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=outcome,
            hits=hits,
            updated_status=outcome_to_source_status(outcome),
            duration_ms=elapsed_ms,
            diagnostics=res.diagnostics,
        )


class PubMedAdapter(BaseSourceAdapter):
    """Searches biomedical & scientific abstracts via NCBI E-utilities (esearch + esummary)."""

    _ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
    _ESUMMARY_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        query = _search_term_for_academic(phone)

        search_res = await fetch_with_retry(
            ctx.client,
            "GET",
            self._ESEARCH_URL,
            source_id=self.source_id,
            provider_config_status="public_endpoint",
            params={"db": "pubmed", "term": query, "retmode": "json", "retmax": 8},
            headers={"User-Agent": ctx.settings.user_agent},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="eutils.ncbi.nlm.nih.gov",
        )
        if search_res.outcome is not None:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=search_res.outcome,
                error_message=search_res.error_message,
                updated_status=outcome_to_source_status(search_res.outcome),
                duration_ms=elapsed_ms,
                diagnostics=search_res.diagnostics,
            )

        assert search_res.response is not None
        try:
            id_list = ((search_res.response.json().get("esearchresult") or {}).get("idlist")) or []
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            outcome = classify_exception(exc)
            msg = sanitize_message(f"PubMed esearch invalid JSON: {exc}")
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=outcome,
                error_message=msg,
                updated_status=outcome_to_source_status(outcome),
                duration_ms=elapsed_ms,
                diagnostics=search_res.diagnostics,
            )

        if not id_list:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=SourceOutcome.NO_RESULTS,
                updated_status=outcome_to_source_status(SourceOutcome.NO_RESULTS),
                duration_ms=elapsed_ms,
                diagnostics=search_res.diagnostics,
            )

        sum_res = await fetch_with_retry(
            ctx.client,
            "GET",
            self._ESUMMARY_URL,
            source_id=self.source_id,
            provider_config_status="public_endpoint",
            params={"db": "pubmed", "id": ",".join(id_list), "retmode": "json"},
            headers={"User-Agent": ctx.settings.user_agent},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="eutils.ncbi.nlm.nih.gov",
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if sum_res.outcome is not None:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=sum_res.outcome,
                error_message=sum_res.error_message,
                updated_status=outcome_to_source_status(sum_res.outcome),
                duration_ms=elapsed_ms,
                diagnostics=sum_res.diagnostics,
            )

        assert sum_res.response is not None
        try:
            result_map = sum_res.response.json().get("result") or {}
        except Exception as exc:
            outcome = classify_exception(exc)
            msg = sanitize_message(f"PubMed esummary invalid JSON: {exc}")
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=outcome,
                error_message=msg,
                updated_status=outcome_to_source_status(outcome),
                duration_ms=elapsed_ms,
                diagnostics=sum_res.diagnostics,
            )

        hits: list[RawSourceHit] = []
        for pmid in id_list:
            rec = result_map.get(str(pmid))
            if not isinstance(rec, dict):
                continue
            title = clean_snippet(rec.get("title") or f"PubMed #{pmid}", 180)
            journal = rec.get("fulljournalname") or rec.get("source") or ""
            pubdate = rec.get("pubdate") or ""
            authors = ", ".join(
                a.get("name", "") for a in (rec.get("authors") or [])[:3] if isinstance(a, dict)
            )
            snippet = clean_snippet(f"{authors} ({pubdate}) {journal}".strip())
            hits.append(
                RawSourceHit(
                    source_id=self.source_id,
                    source_name=self.source_name,
                    url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                    title=title,
                    snippet=snippet,
                    category=self.category,
                    query_used=query,
                )
            )

        outcome = SourceOutcome.AVAILABLE if hits else SourceOutcome.NO_RESULTS
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=outcome,
            hits=hits,
            updated_status=outcome_to_source_status(outcome),
            duration_ms=elapsed_ms,
            diagnostics=sum_res.diagnostics,
        )


class ZenodoAdapter(BaseSourceAdapter):
    """Searches open research datasets, papers, and PDFs via Zenodo REST API."""

    _ENDPOINT = "https://zenodo.org/api/records"

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        query = _search_term_for_academic(phone)

        res = await fetch_with_retry(
            ctx.client,
            "GET",
            self._ENDPOINT,
            source_id=self.source_id,
            provider_config_status="public_endpoint",
            params={"q": query, "size": 8},
            headers={"User-Agent": ctx.settings.user_agent},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="zenodo.org",
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        if res.outcome is not None:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=res.outcome,
                error_message=res.error_message,
                updated_status=outcome_to_source_status(res.outcome),
                duration_ms=elapsed_ms,
                diagnostics=res.diagnostics,
            )

        assert res.response is not None
        try:
            records = ((res.response.json().get("hits") or {}).get("hits")) or []
        except Exception as exc:
            outcome = classify_exception(exc)
            msg = sanitize_message(f"Zenodo invalid JSON: {exc}")
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=outcome,
                error_message=msg,
                updated_status=outcome_to_source_status(outcome),
                duration_ms=elapsed_ms,
                diagnostics=res.diagnostics,
            )

        hits: list[RawSourceHit] = []
        for rec in records:
            rec_id = rec.get("id")
            links = rec.get("links") or {}
            url = links.get("self_html") or links.get("html") or rec.get("doi_url") or (
                f"https://zenodo.org/records/{rec_id}" if rec_id else ""
            )
            if not url:
                continue
            meta = rec.get("metadata") or {}
            title = clean_snippet(meta.get("title") or f"Zenodo Record #{rec_id}", 180)
            desc = clean_snippet(meta.get("description") or "", 360)
            hits.append(
                RawSourceHit(
                    source_id=self.source_id,
                    source_name=self.source_name,
                    url=url,
                    title=title,
                    snippet=desc,
                    category=self.category,
                    query_used=query,
                )
            )

        outcome = SourceOutcome.AVAILABLE if hits else SourceOutcome.NO_RESULTS
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=outcome,
            hits=hits,
            updated_status=outcome_to_source_status(outcome),
            duration_ms=elapsed_ms,
            diagnostics=res.diagnostics,
        )


class DOAJAdapter(BaseSourceAdapter):
    """Searches Directory of Open Access Journals (DOAJ) via public REST API."""

    _BASE_ENDPOINT = "https://doaj.org/api/search/articles"

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        query = _search_term_for_academic(phone)
        url = f"{self._BASE_ENDPOINT}/{quote(query, safe='')}"

        res = await fetch_with_retry(
            ctx.client,
            "GET",
            url,
            source_id=self.source_id,
            provider_config_status="public_endpoint",
            params={"pageSize": 8},
            headers={"User-Agent": ctx.settings.user_agent},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="doaj.org",
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        if res.outcome is not None:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=res.outcome,
                error_message=res.error_message,
                updated_status=outcome_to_source_status(res.outcome),
                duration_ms=elapsed_ms,
                diagnostics=res.diagnostics,
            )

        assert res.response is not None
        try:
            items = res.response.json().get("results") or []
        except Exception as exc:
            outcome = classify_exception(exc)
            msg = sanitize_message(f"DOAJ invalid JSON: {exc}")
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=outcome,
                error_message=msg,
                updated_status=outcome_to_source_status(outcome),
                duration_ms=elapsed_ms,
                diagnostics=res.diagnostics,
            )

        hits: list[RawSourceHit] = []
        for item in items:
            bib = item.get("bibjson") or {}
            links = bib.get("link") or []
            art_url = next((l.get("url") for l in links if isinstance(l, dict) and l.get("url")), "")
            if not art_url and item.get("id"):
                art_url = f"https://doaj.org/article/{item['id']}"
            if not art_url:
                continue
            title = clean_snippet(bib.get("title") or "DOAJ Article", 180)
            abstract = clean_snippet(bib.get("abstract") or "", 360)
            hits.append(
                RawSourceHit(
                    source_id=self.source_id,
                    source_name=self.source_name,
                    url=art_url,
                    title=title,
                    snippet=abstract,
                    category=self.category,
                    query_used=query,
                )
            )

        outcome = SourceOutcome.AVAILABLE if hits else SourceOutcome.NO_RESULTS
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=outcome,
            hits=hits,
            updated_status=outcome_to_source_status(outcome),
            duration_ms=elapsed_ms,
            diagnostics=res.diagnostics,
        )
