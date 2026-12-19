"""Unit tests for direct research API adapters (arXiv, Europe PMC, PubMed, Zenodo, DOAJ)."""

from __future__ import annotations

import httpx
import pytest

from app.core.phone_parser import parse_keyword_query
from app.core.query_generator import QueryGenerator
from app.schemas.result import SourceCategory, SourceOutcome
from app.sources.base import ExecutionContext
from app.sources.registry import SourceRegistry
from app.utils.robots import RobotsTxtChecker
from app.utils.security import HostRateLimiter


@pytest.mark.asyncio
async def test_arxiv_europepmc_zenodo_doaj_and_pubmed_adapters(temp_settings):
    arxiv_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>http://arxiv.org/abs/2409.11672v3</id>
        <title>OSINT Clinic Paper</title>
        <summary>Study on open source intelligence methods.</summary>
        <author><name>Jane Doe</name></author>
      </entry>
    </feed>"""

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "export.arxiv.org" in url:
            return httpx.Response(200, text=arxiv_xml)
        if "ebi.ac.uk/europepmc" in url:
            return httpx.Response(
                200,
                json={
                    "resultList": {
                        "result": [
                            {
                                "id": "PPR123",
                                "source": "PPR",
                                "title": "OSINT in Healthcare",
                                "authorString": "Smith A",
                                "pubYear": "2025",
                            }
                        ]
                    }
                },
            )
        if "esearch.fcgi" in url:
            return httpx.Response(200, json={"esearchresult": {"idlist": ["43201294"]}})
        if "esummary.fcgi" in url:
            return httpx.Response(
                200,
                json={
                    "result": {
                        "43201294": {
                            "title": "PubMed OSINT Study",
                            "fulljournalname": "JMIR",
                            "pubdate": "2025",
                            "authors": [{"name": "Doe J"}],
                        }
                    }
                },
            )
        if "zenodo.org/api/records" in url:
            return httpx.Response(
                200,
                json={
                    "hits": {
                        "hits": [
                            {
                                "id": 999111,
                                "links": {"self_html": "https://zenodo.org/records/999111"},
                                "metadata": {"title": "Zenodo OSINT Dataset", "description": "Public dataset"},
                            }
                        ]
                    }
                },
            )
        if "doaj.org/api/search/articles" in url:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "doaj_1",
                            "bibjson": {
                                "title": "DOAJ Open OSINT Journal",
                                "abstract": "Open access paper",
                                "link": [{"url": "https://journal.example.org/paper/1"}],
                            },
                        }
                    ]
                },
            )
        return httpx.Response(404)

    reg = SourceRegistry(settings=temp_settings)
    kw = parse_keyword_query("OSINT")
    transport = httpx.MockTransport(handler)

    async with httpx.AsyncClient(transport=transport) as client:
        ctx = ExecutionContext(
            client=client,
            settings=temp_settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
        )
        for sid in ("arxiv", "europepmc", "pubmed", "zenodo", "doaj"):
            adapter = reg.build_adapter(reg._definitions[sid])
            res = await adapter.search(kw, ctx)
            assert res.outcome == SourceOutcome.AVAILABLE, f"{sid} failed: {res.error_message}"
            assert len(res.hits) == 1
            assert res.hits[0].category == SourceCategory.DOCUMENTS


def test_registry_has_grouped_academic_and_docs_vn(temp_settings, db_session):
    reg = SourceRegistry(settings=temp_settings)
    reg.sync_to_db(db_session)
    adapters, _ = reg.get_active_adapters(
        db_session,
        categories=[SourceCategory.SEARCH_ENGINES, SourceCategory.DOCUMENTS],
        search_mode="fast_grouped",
    )
    ids = {a.source_id for a in adapters}
    assert {"arxiv", "pubmed", "europepmc", "zenodo", "doaj", "openalex", "crossref"}.issubset(ids)
    assert "group_academic" in ids
    assert "group_docs_vn" in ids
