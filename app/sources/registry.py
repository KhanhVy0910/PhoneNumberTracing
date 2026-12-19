"""Source Registry for loading, persisting, toggling, and instantiating OSINT adapters."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database.models import Source
from app.schemas.result import SourceCategory, SourceSchema, SourceStatus
from app.sources.base import BaseSearchProvider, BaseSourceAdapter, SourceDefinition
from app.sources.classifieds.chotot import ChototAdapter
from app.sources.documents.academic_apis import CrossrefAdapter, OpenAlexAdapter
from app.sources.documents.archive_org import ArchiveOrgAdapter
from app.sources.documents.research_apis import (
    ArxivAdapter,
    DOAJAdapter,
    EuropePMCAdapter,
    PubMedAdapter,
    ZenodoAdapter,
)
from app.sources.forums.tinhte import TinhteAdapter
from app.sources.grouped_search import GroupedSearchAdapter
from app.sources.messaging.github import GitHubAdapter
from app.sources.messaging.stackoverflow import StackOverflowAdapter
from app.sources.search_engines.bing import BingSearchAdapter
from app.sources.search_engines.brave import BraveSearchAdapter
from app.sources.search_engines.duckduckgo import DuckDuckGoAdapter
from app.sources.search_engines.google import GoogleSearchAdapter
from app.sources.search_engines.mock import MockSearchProvider
from app.sources.search_indexed import SearchIndexedDomainAdapter


class SourceRegistry:
    """Central registry connecting declarative source definitions, DB state, and adapters."""

    def __init__(self, config_path: Optional[Path] = None, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        self._config_path = config_path or self._settings.sources_config_path
        self._definitions: dict[str, SourceDefinition] = {}
        self.load_definitions()

    def load_definitions(self) -> None:
        """Load source catalog from config/sources.json."""
        raw_items = json.loads(self._config_path.read_text(encoding="utf-8"))
        self._definitions.clear()
        for item in raw_items:
            defn = SourceDefinition(
                id=item["id"],
                name=item["name"],
                domain=item["domain"],
                category=SourceCategory(item["category"]),
                source_type=item.get("source_type", "web"),
                integration_method=item.get("integration_method", "search_indexed"),
                enabled=bool(item.get("enabled", True)),
                availability=item.get("availability", "available"),
                status=SourceStatus(item.get("status", "not_tested")),
                priority=item.get("priority", "P1"),
                description=item.get("description", ""),
                adapter_type=item.get("adapter_type", "search_indexed"),
            )
            # Reflect runtime API key / token presence honestly
            if defn.id == "google":
                has_key = bool(
                    (self._settings.google_cse_api_key and self._settings.google_cse_cx)
                    or self._settings.serper_api_key
                )
                defn.status = SourceStatus.AVAILABLE if has_key else SourceStatus.CONFIGURATION_ERROR
                defn.availability = "available" if has_key else "requires_api_key"
            elif defn.id == "bing":
                has_bing_key = bool(self._settings.bing_search_api_key)
                defn.status = SourceStatus.AVAILABLE if has_bing_key else SourceStatus.CONFIGURATION_ERROR
                defn.availability = "available" if has_bing_key else "requires_api_key"
            elif defn.id == "brave":
                has_brave_key = bool(self._settings.brave_search_api_key)
                defn.status = SourceStatus.AVAILABLE if has_brave_key else SourceStatus.CONFIGURATION_ERROR
                defn.availability = "available" if has_brave_key else "requires_api_key"
            elif defn.id == "mock_provider":
                defn.enabled = self._settings.enable_mock_provider
                defn.status = (
                    SourceStatus.AVAILABLE if self._settings.enable_mock_provider else SourceStatus.NOT_TESTED
                )
            self._definitions[defn.id] = defn

    def sync_to_db(self, db: Session) -> None:
        """Insert missing sources into SQLite while preserving existing user enabled toggles."""
        existing_map = {row.id: row for row in db.query(Source).all()}
        for defn in self._definitions.values():
            row = existing_map.get(defn.id)
            if row is None:
                db.add(
                    Source(
                        id=defn.id,
                        name=defn.name,
                        domain=defn.domain,
                        category=defn.category.value,
                        source_type=defn.source_type,
                        integration_method=defn.integration_method,
                        enabled=defn.enabled,
                        status=defn.status.value,
                        availability=defn.availability,
                        priority=defn.priority,
                        description=defn.description,
                    )
                )
            else:
                # Update static metadata without overriding user toggle
                row.name = defn.name
                row.domain = defn.domain
                row.category = defn.category.value
                row.source_type = defn.source_type
                row.integration_method = defn.integration_method
                row.availability = defn.availability
                row.priority = defn.priority
                row.description = defn.description
                if defn.id in ("google", "bing", "brave"):
                    row.status = defn.status.value
                if defn.id == "mock_provider" and not self._settings.enable_mock_provider:
                    row.enabled = False
        # Prune sources removed from config/sources.json
        for sid, row in existing_map.items():
            if sid not in self._definitions:
                db.delete(row)
        db.commit()

    def list_sources(self, db: Session) -> list[SourceSchema]:
        """Return all registered sources merged with persisted DB state."""
        rows = {row.id: row for row in db.query(Source).all()}
        result: list[SourceSchema] = []
        for defn in self._definitions.values():
            row = rows.get(defn.id)
            if row:
                result.append(
                    SourceSchema(
                        id=row.id,
                        name=row.name,
                        domain=row.domain,
                        category=SourceCategory(row.category),
                        source_type=row.source_type,
                        integration_method=row.integration_method,
                        enabled=row.enabled,
                        availability=row.availability,
                        status=SourceStatus(row.status),
                        priority=row.priority,
                        last_checked=row.last_checked,
                        description=row.description,
                    )
                )
            else:
                result.append(
                    SourceSchema(
                        id=defn.id,
                        name=defn.name,
                        domain=defn.domain,
                        category=defn.category,
                        source_type=defn.source_type,
                        integration_method=defn.integration_method,
                        enabled=defn.enabled,
                        availability=defn.availability,
                        status=defn.status,
                        priority=defn.priority,
                        description=defn.description,
                    )
                )
        return result

    def set_enabled(self, db: Session, source_id: str, enabled: bool) -> Optional[SourceSchema]:
        """Toggle enabled flag for a source in SQLite."""
        row = db.query(Source).filter(Source.id == source_id).first()
        if row is None:
            return None
        row.enabled = enabled
        db.commit()
        db.refresh(row)
        return SourceSchema(
            id=row.id,
            name=row.name,
            domain=row.domain,
            category=SourceCategory(row.category),
            source_type=row.source_type,
            integration_method=row.integration_method,
            enabled=row.enabled,
            availability=row.availability,
            status=SourceStatus(row.status),
            priority=row.priority,
            last_checked=row.last_checked,
            description=row.description,
        )

    def update_source_status(
        self, db: Session, source_id: str, status: SourceStatus
    ) -> None:
        """Persist latest availability/integration status after a live check."""
        row = db.query(Source).filter(Source.id == source_id).first()
        if row is not None:
            row.status = status.value
            row.last_checked = datetime.now(timezone.utc)
            db.commit()

    def build_adapter(self, definition: SourceDefinition) -> BaseSourceAdapter:
        """Instantiate concrete adapter for a SourceDefinition."""
        adapter_map = {
            "bing": BingSearchAdapter,
            "brave": BraveSearchAdapter,
            "google": GoogleSearchAdapter,
            "duckduckgo": DuckDuckGoAdapter,
            "mock": MockSearchProvider,
            "github": GitHubAdapter,
            "stackoverflow": StackOverflowAdapter,
            "archive_org": ArchiveOrgAdapter,
            "openalex": OpenAlexAdapter,
            "crossref": CrossrefAdapter,
            "arxiv": ArxivAdapter,
            "pubmed": PubMedAdapter,
            "europepmc": EuropePMCAdapter,
            "zenodo": ZenodoAdapter,
            "doaj": DOAJAdapter,
            "tinhte": TinhteAdapter,
            "chotot": ChototAdapter,
            "search_indexed": SearchIndexedDomainAdapter,
        }
        cls = adapter_map.get(definition.adapter_type, SearchIndexedDomainAdapter)
        return cls(definition)

    def get_active_adapters(
        self,
        db: Session,
        source_ids: Optional[list[str]] = None,
        categories: Optional[list[SourceCategory]] = None,
        search_mode: str = "fast_grouped",
    ) -> tuple[list[BaseSourceAdapter], list[BaseSearchProvider]]:
        """Return enabled adapters matching filters, plus the ordered search provider pool.

        In `fast_grouped` mode (when source_ids is not explicitly narrowed), collapses
        37+ individual `search_indexed` domain adapters into 6 grouped OSINT queries
        (Social, Zalo/Messaging, Public Zalo/Contact Mentions, Forums/Comments,
        Recruitment, Classifieds/Docs) to save ~85% Serper quota and latency.
        """
        db_rows = {row.id: row for row in db.query(Source).all()}
        adapters: list[BaseSourceAdapter] = []
        provider_pool: list[BaseSearchProvider] = []

        # Build provider pool first (Google CSE/Serper -> Brave -> Bing -> DuckDuckGo)
        for pid in ("google", "brave", "bing", "duckduckgo"):
            defn = self._definitions.get(pid)
            if not defn:
                continue
            row = db_rows.get(pid)
            if row and not row.enabled:
                continue
            adapter = self.build_adapter(defn)
            if isinstance(adapter, BaseSearchProvider):
                provider_pool.append(adapter)

        category_set = set(categories) if categories else None
        source_id_set = set(source_ids) if source_ids else None

        grouped_candidates: list[SourceDefinition] = []
        for defn in self._definitions.values():
            if defn.id == "mock_provider" and not self._settings.enable_mock_provider:
                continue
            row = db_rows.get(defn.id)
            is_enabled = row.enabled if row is not None else defn.enabled
            if not is_enabled:
                continue
            if source_id_set is not None and defn.id not in source_id_set:
                continue
            if category_set is not None and defn.category not in category_set:
                continue

            if (
                search_mode == "fast_grouped"
                and source_id_set is None
                and defn.adapter_type in ("search_indexed", "tinhte")
            ):
                grouped_candidates.append(defn)
            else:
                adapters.append(self.build_adapter(defn))

        if grouped_candidates:
            domain_map = {
                d.domain.lower().lstrip("www."): d for d in grouped_candidates
            }
            by_cat: dict[SourceCategory, list[str]] = {}
            for d in grouped_candidates:
                by_cat.setdefault(d.category, []).append(d.domain)

            doc_defs = [d for d in grouped_candidates if d.category == SourceCategory.DOCUMENTS]
            academic_domains = [d.domain for d in doc_defs if d.source_type == "academic"]
            doc_platform_domains = [d.domain for d in doc_defs if d.source_type != "academic"]

            group_specs = [
                (
                    "group_social",
                    "Social Media (Grouped)",
                    SourceCategory.SOCIAL_MEDIA,
                    by_cat.get(SourceCategory.SOCIAL_MEDIA, []),
                    "",
                    True,
                    "Grouped public index scan across enabled social networks.",
                ),
                (
                    "group_messaging",
                    "Zalo & Messaging (Public)",
                    SourceCategory.MESSAGING,
                    by_cat.get(SourceCategory.MESSAGING, []) + ["oa.zalo.me"],
                    "",
                    True,
                    "Grouped public index scan across Zalo, Telegram, WhatsApp, Viber, and dev pages.",
                ),
                (
                    "group_zalo_mentions",
                    "Zalo & Bio Mentions (Web)",
                    SourceCategory.MESSAGING,
                    [],
                    '("zalo" OR "zalo.me" OR "kb zalo" OR "zalo:")',
                    False,
                    "Cross-web public posts and bios mentioning Zalo alongside the target query.",
                ),
                (
                    "group_forums",
                    "Forums & Comments (Grouped)",
                    SourceCategory.FORUMS,
                    by_cat.get(SourceCategory.FORUMS, []),
                    "",
                    True,
                    "Grouped public index scan across enabled forums and threads.",
                ),
                (
                    "group_comments_discuss",
                    "Comments & Scam/Review (Web)",
                    SourceCategory.FORUMS,
                    [],
                    '("bình luận" OR "comment" OR "lừa đảo" OR "review" OR "phản hồi")',
                    False,
                    "Cross-web public comments, reviews, and community reports.",
                ),
                (
                    "group_recruitment",
                    "Recruitment (Grouped)",
                    SourceCategory.RECRUITMENT,
                    by_cat.get(SourceCategory.RECRUITMENT, []),
                    "",
                    True,
                    "Grouped public index scan across recruitment platforms.",
                ),
                (
                    "group_academic",
                    "Academic & Scholar (Grouped)",
                    SourceCategory.DOCUMENTS,
                    academic_domains,
                    "",
                    True,
                    "Grouped public index scan across Google Scholar, Semantic Scholar, ResearchGate, Academia, IEEE, Springer, ScienceDirect.",
                ),
                (
                    "group_docs_vn",
                    "Documents & Theses (Grouped)",
                    SourceCategory.DOCUMENTS,
                    doc_platform_domains,
                    "",
                    True,
                    "Grouped public index scan across Scribd, Studocu, SlideShare, Issuu, Canva, TaiLieu.vn, LuanVan, 123doc.",
                ),
                (
                    "group_classifieds",
                    "Classifieds & Marketplaces (Grouped)",
                    SourceCategory.CLASSIFIEDS,
                    by_cat.get(SourceCategory.CLASSIFIEDS, []),
                    "",
                    True,
                    "Grouped public index scan across public classifieds and marketplaces.",
                ),
            ]
            for gid, gname, gcat, gdomains, gsuffix, strict, gdesc in group_specs:
                if strict and not gdomains:
                    continue
                if not strict and gid == "group_zalo_mentions" and not by_cat.get(SourceCategory.MESSAGING):
                    continue
                if not strict and gid == "group_comments_discuss" and not by_cat.get(SourceCategory.FORUMS):
                    continue
                gdef = SourceDefinition(
                    id=gid,
                    name=gname,
                    domain="grouped.osint",
                    category=gcat,
                    source_type="grouped_search",
                    integration_method="grouped_search_indexed",
                    enabled=True,
                    availability="via_search_provider",
                    status=SourceStatus.AVAILABLE,
                    priority="P1",
                    description=gdesc,
                    adapter_type="grouped_search",
                )
                adapters.append(
                    GroupedSearchAdapter(
                        definition=gdef,
                        domains=gdomains,
                        domain_source_map=domain_map,
                        extra_query_suffix=gsuffix,
                        strict_domain_filter=strict,
                    )
                )

        return adapters, provider_pool
