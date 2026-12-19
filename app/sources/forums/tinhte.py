"""Tinh Tế (tinhte.vn) adapter using search-indexed public pages (search UI is client-side JS)."""

from __future__ import annotations

from app.core.phone_parser import ParsedPhone
from app.sources.base import BaseSourceAdapter, ExecutionContext, SourceExecutionResult
from app.sources.search_indexed import SearchIndexedDomainAdapter


class TinhteAdapter(BaseSourceAdapter):
    """Queries public indexed threads on tinhte.vn via configured search providers.

    Direct HTML GET on tinhte.vn/search/ returns an empty client-side JS shell,
    so search-provider indexing is used accurately without fake HTML parsing.
    """

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        return await SearchIndexedDomainAdapter(self.definition).search(phone, ctx)
