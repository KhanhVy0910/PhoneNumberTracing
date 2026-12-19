# PhoneScope — Source Integration Report (47 Sources)

Status definitions follow Section 4.8 rules:
- **Integrated (`direct_api` / `direct_public_search`):** Directly integrated with live verified public API or public search endpoint.
- **Integrated (`search_indexed`):** Integrated via active search provider (`site:<domain>`) with strict domain filtering; requires an active search provider key (`GOOGLE_CSE_API_KEY`+`GOOGLE_CSE_CX`, `SERPER_API_KEY`, or `BING_SEARCH_API_KEY`) for full web-index coverage.
- **Available:** Adapter configured; either rate-limited by upstream bot-checks (`DuckDuckGo` HTTP 202) or public web mentions only (`Telegram`, `Zalo`, `WhatsApp`, `Viber`, Social Media, `Google Scholar`).
- **Restricted:** Upstream requires API key not yet set in `.env` (`Google Search` when `GOOGLE_CSE_API_KEY`/`SERPER_API_KEY` is blank) or blocks direct unauthenticated crawling (`voz.vn`, `reddit.com`, etc.).
- **Not Tested:** Disabled test-only provider (`mock_provider`).

---

## 1. Search Engines (Priority P0)

| Source ID | Name | Domain | Method | Status | Notes |
|---|---|---|---|---|---|
| `bing` | Bing Search | `bing.com` | `public_rss_and_api` | Integrated (API) / Restricted (unauth RSS) | Official Bing v7 API via `BING_SEARCH_API_KEY`; unauth RSS strictly validates digit overlap and rejects decoy fallback pages |
| `google` | Google Search | `google.com` | `custom_search_api` | Restricted (until keyed) | Uses `GOOGLE_CSE_API_KEY` + `GOOGLE_CSE_CX` or `SERPER_API_KEY` when configured |
| `duckduckgo` | DuckDuckGo | `duckduckgo.com` | `instant_answer_and_html` | Available / Restricted on 202 | Strictly respects HTTP 202 bot challenge without bypass |
| `mock_provider` | Mock Test Provider | `mock.phonescope.local` | `mock` | Not Tested | Disabled by default; only runs if `ENABLE_MOCK_PROVIDER=true` |

## 2. Recruitment Websites (Priority P1)

| Source ID | Name | Domain | Method | Status |
|---|---|---|---|---|
| `topcv` | TopCV | `topcv.vn` | `search_indexed` | Integrated (via search provider) |
| `vietnamworks` | VietnamWorks | `vietnamworks.com` | `search_indexed` | Integrated (via search provider) |
| `careerviet` | CareerViet | `careerviet.vn` | `search_indexed` | Integrated (via search provider) |
| `vieclam24h` | Vieclam24h | `vieclam24h.vn` | `search_indexed` | Integrated (via search provider) |
| `indeed` | Indeed | `indeed.com` | `search_indexed` | Integrated (via search provider) |
| `glints` | Glints | `glints.com` | `search_indexed` | Integrated (via search provider) |
| `ybox` | YBOX | `ybox.vn` | `search_indexed` | Integrated (via search provider) |

## 3. Academic & Documents (Priority P1)

| Source ID | Name | Domain | Method | Status | Notes |
|---|---|---|---|---|---|
| `archive_org` | Internet Archive | `archive.org` | `direct_rest_api` | **Integrated (Live API)** | `archive.org/advancedsearch.php` |
| `openalex` | OpenAlex | `openalex.org` | `direct_rest_api` | **Integrated (Live API)** | `api.openalex.org/works` |
| `crossref` | Crossref | `crossref.org` | `direct_rest_api` | **Integrated (Live API)** | `api.crossref.org/works` |
| `scribd` | Scribd | `scribd.com` | `search_indexed` | Integrated (via search provider) | Public metadata only (no paywall bypass) |
| `studocu` | Studocu | `studocu.com` | `search_indexed` | Integrated (via search provider) | Public metadata only |
| `academia` | Academia.edu | `academia.edu` | `search_indexed` | Integrated (via search provider) | Public metadata only |
| `researchgate` | ResearchGate | `researchgate.net` | `search_indexed` | Integrated (via search provider) | Public metadata only |
| `google_scholar` | Google Scholar | `scholar.google.com` | `search_indexed` | Available (via search provider) | Public indexed citations only |
| `slideshare` | SlideShare | `slideshare.net` | `search_indexed` | Integrated (via search provider) | Public presentations |
| `issuu` | Issuu | `issuu.com` | `search_indexed` | Integrated (via search provider) | Public publications |
| `canva` | Canva (Public Sites) | `canva.com` | `search_indexed` | Integrated (via search provider) | Publicly shared Canva sites only |

## 4. Social Media (Priority P1 — Public Indexed Content Only)

| Source ID | Name | Domain | Method | Status |
|---|---|---|---|---|
| `facebook` | Facebook (Public Index) | `facebook.com` | `search_indexed` | Available (public mentions only; no private lookup) |
| `instagram` | Instagram (Public Index) | `instagram.com` | `search_indexed` | Available (public mentions only) |
| `x` | X (Public Index) | `x.com` | `search_indexed` | Available (public mentions only) |
| `tiktok` | TikTok (Public Index) | `tiktok.com` | `search_indexed` | Available (public mentions only) |
| `linkedin` | LinkedIn (Public Index) | `linkedin.com` | `search_indexed` | Available (public mentions only) |
| `threads` | Threads (Public Index) | `threads.net` | `search_indexed` | Available (public mentions only) |

## 5. Messaging & Developer Platforms (Priority P2)

| Source ID | Name | Domain | Method | Status | Notes |
|---|---|---|---|---|---|
| `github` | GitHub | `github.com` | `direct_rest_api` | **Integrated (Live API)** | Issues/repos public API + code search when `GITHUB_TOKEN` set |
| `stackoverflow` | Stack Overflow | `stackoverflow.com` | `direct_rest_api` | **Integrated (Live API)** | StackExchange API 2.3 `/search/excerpts` |
| `google_dev` | Google Developers | `developers.google.com` | `search_indexed` | Integrated (via search provider) | Public docs |
| `topdev` | TopDev | `topdev.vn` | `search_indexed` | Integrated (via search provider) | Public listings |
| `telegram` | Telegram (Public Web) | `t.me` | `search_indexed` | Available (public `t.me` mentions only; private lookup not supported) |
| `zalo` | Zalo (Public Pages) | `zalo.me` | `search_indexed` | Available (public `zalo.me` pages only; private lookup not supported) |
| `whatsapp` | WhatsApp (Public Links) | `wa.me` | `search_indexed` | Available (public `wa.me` links only; private lookup not supported) |
| `viber` | Viber (Public Pages) | `viber.com` | `search_indexed` | Available (public channels only; private lookup not supported) |

## 6. Forums & Communities (Priority P2)

| Source ID | Name | Domain | Method | Status | Notes |
|---|---|---|---|---|---|
| `tinhte` | Tinh Tế | `tinhte.vn` | `direct_public_search` | **Integrated (Direct + Fallback)** | Respects `robots.txt`; falls back to search-indexed |
| `voz` | Voz | `voz.vn` | `search_indexed` | Integrated (via search provider) | Direct access blocked by Cloudflare 403 (respected) |
| `webtretho` | Webtretho | `webtretho.com` | `search_indexed` | Integrated (via search provider) | Public indexed threads |
| `reddit` | Reddit | `reddit.com` | `search_indexed` | Integrated (via search provider) | Direct `.json` returns 403 without OAuth (respected) |
| `otofun` | Otofun | `otofun.net` | `search_indexed` | Integrated (via search provider) | Public indexed threads |

## 7. Public Classifieds & Marketplaces (Priority P2)

| Source ID | Name | Domain | Method | Status | Notes |
|---|---|---|---|---|---|
| `chotot` | Chợ Tốt | `chotot.com` | `direct_public_api` | **Integrated (Live API)** | Public `gateway.chotot.com/v1/public/ad-listing` |
| `muaban` | Muaban.net | `muaban.net` | `search_indexed` | Integrated (via search provider) | Public listings |
| `batdongsan` | Batdongsan.com.vn | `batdongsan.com.vn` | `search_indexed` | Integrated (via search provider) | Public listings |
| `nhatot` | Nhà Tốt | `nhatot.com` | `search_indexed` | Integrated (via search provider) | Public listings |
| `shopee` | Shopee | `shopee.vn` | `search_indexed` | Integrated (via search provider) | Public shop pages |
| `tiki` | Tiki | `tiki.vn` | `search_indexed` | Integrated (via search provider) | Public seller pages |
