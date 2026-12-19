"""Gemini 3.5 Flash Lite AI synthesis layer for meaningful OSINT query/result inference."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Optional

import httpx

from app.config import Settings
from app.core.page_enricher import PublicPageEnricher
from app.schemas.ai import (
    AIAnalysisSchema,
    AIContextCluster,
    AIInferredEntity,
    AIKeyFinding,
)
from app.schemas.result import MatchType, SearchResultSchema, VerificationStatus
from app.utils.http_client import sanitize_message

logger = logging.getLogger("phonescope.ai")

_GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def select_meaningful_results(
    results: list[SearchResultSchema], max_items: int = 16
) -> list[SearchResultSchema]:
    """Filter and rank session results to keep only meaningful evidence for AI synthesis."""
    verified_or_contextual = [
        r
        for r in results
        if r.verification_status == VerificationStatus.VERIFIED
        or r.match_type in (MatchType.EXACT, MatchType.FORMAT, MatchType.CONTEXTUAL)
    ]
    pool = verified_or_contextual if verified_or_contextual else [
        r for r in results if (r.snippet or "").strip()
    ]

    type_priority = {
        "post": 0,
        "account": 1,
        "comment": 2,
        "listing": 3,
        "document": 4,
        "webpage": 5,
    }
    match_priority = {
        MatchType.EXACT: 0,
        MatchType.FORMAT: 1,
        MatchType.CONTEXTUAL: 2,
        MatchType.INDIRECT: 3,
    }
    ranked = sorted(
        pool,
        key=lambda r: (
            match_priority.get(r.match_type, 9),
            type_priority.get(r.trace_type, 9),
            r.domain.lower(),
        ),
    )
    return ranked[:max_items]


def _parse_gemini_json(raw_text: str) -> dict:
    """Parse Gemini JSON response, recovering gracefully if output was truncated mid-stream."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Recover truncated JSON by closing any open string and open brackets/braces
    stack: list[str] = []
    in_string = False
    escape = False
    last_safe_idx = 0

    for idx, ch in enumerate(text):
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            if not in_string:
                last_safe_idx = idx + 1
            continue
        if in_string:
            continue
        if ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack:
                stack.pop()
            last_safe_idx = idx + 1
        elif ch in (",", ":") or ch.isalnum():
            if ch not in (",", ":"):
                last_safe_idx = idx + 1

    candidate = text
    if in_string:
        if candidate.endswith("\\"):
            candidate = candidate[:-1]
        candidate = candidate + '"'

    # Trim dangling comma or incomplete key without value before closing
    candidate = candidate.rstrip()
    while candidate.endswith(","):
        candidate = candidate[:-1].rstrip()
    if candidate.endswith(":"):
        candidate = candidate + " null"

    # Recompute closing stack on candidate
    close_stack: list[str] = []
    in_str = False
    esc = False
    for ch in candidate:
        if esc:
            esc = False
            continue
        if ch == "\\" and in_str:
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            close_stack.append("}")
        elif ch == "[":
            close_stack.append("]")
        elif ch in ("}", "]") and close_stack:
            close_stack.pop()

    repaired = candidate + "".join(reversed(close_stack))
    try:
        return json.loads(repaired)
    except json.JSONDecodeError:
        # Fallback: truncate back to last comma before last safe point and close
        comma_pos = text[: max(last_safe_idx, 1)].rfind(",")
        if comma_pos > 0:
            sub = text[:comma_pos].rstrip()
            sub_stack: list[str] = []
            s_in = False
            s_esc = False
            for ch in sub:
                if s_esc:
                    s_esc = False
                    continue
                if ch == "\\" and s_in:
                    s_esc = True
                    continue
                if ch == '"':
                    s_in = not s_in
                    continue
                if s_in:
                    continue
                if ch == "{":
                    sub_stack.append("}")
                elif ch == "[":
                    sub_stack.append("]")
                elif ch in ("}", "]") and sub_stack:
                    sub_stack.pop()
            return json.loads(sub + "".join(reversed(sub_stack)))
        raise


class GeminiOSINTAnalyzer:
    """Synthesizes meaningful public OSINT inferences using Gemini REST API."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._enricher = PublicPageEnricher(settings=settings)

    def _build_prompt(
        self,
        phone_masked: str,
        region_code: str,
        hits: list[SearchResultSchema],
        enriched_excerpts: dict[str, str],
    ) -> str:
        evidence_payload = []
        for idx, r in enumerate(hits):
            entry = {
                "index": idx + 1,
                "source": r.source_name,
                "domain": r.domain,
                "category": r.category.value,
                "trace_type": r.trace_type,
                "match_type": r.match_type.value,
                "verification_status": r.verification_status.value,
                "title": r.title,
                "snippet": r.snippet,
                "url": r.url,
                "query_used": r.query_used,
            }
            if r.url in enriched_excerpts:
                entry["page_excerpt"] = enriched_excerpts[r.url]
            evidence_payload.append(entry)

        target_desc = (
            f"từ khóa / chuỗi tìm kiếm ({phone_masked})"
            if region_code == "KW"
            else f"SĐT đã che ({phone_masked}, khu vực {region_code})"
        )
        return (
            "Bạn là chuyên gia phân tích OSINT (An toàn thông tin). "
            "Nhiệm vụ của bạn là tổng hợp và suy luận CHỈ DỰA TRÊN bằng chứng công khai dưới đây "
            f"(gồm snippet tìm kiếm và nội dung trích từ trang công khai) cho {target_desc}.\n\n"
            "QUY TẮC BẮT BUỘC:\n"
            "1. Chỉ suy ra thông tin có căn cứ trực tiếp từ title, snippet, page_excerpt, URL được cung cấp.\n"
            "2. KHÔNG bịa đặt danh tính, ngày sinh, địa chỉ, hay khẳng định chắc chắn chủ sở hữu hiện tại.\n"
            "3. Nếu thấy dấu vết công khai nhắc đến Zalo (link zalo.me, tên Zalo ghi trong bài viết/bio, Zalo OA), tổng hợp vào zalo_public_clues kèm trích dẫn; tuyệt đối không suy đoán ngày sinh hay thông tin riêng tư không có trong dữ liệu.\n"
            "4. Gom các kết quả cùng ngữ cảnh vào context_clusters (ví dụ: 'Doanh nghiệp / Tuyển dụng', 'MXH / Tài khoản công khai', 'Diễn đàn / Phản hồi', 'Dữ liệu mẫu Dev').\n"
            "5. Mỗi cluster, entity hoặc finding phải gắn đúng evidence_urls / source_url từ dữ liệu đầu vào.\n"
            "6. Trả lời bằng tiếng Việt, súc tích (tối đa 4 cluster, 5 entity, 5 finding, mỗi mô tả 1-2 câu ngắn gọn).\n\n"
            "Trả về JSON hợp lệ theo đúng cấu trúc:\n"
            "{\n"
            '  "executive_summary": "Tóm tắt 2-4 câu về mức độ xuất hiện và ngữ cảnh chính.",\n'
            '  "exposure_level": "none | low | moderate | high",\n'
            '  "exposure_reason": "Lý do đánh giá mức độ phơi lộ.",\n'
            '  "context_clusters": [\n'
            "    {\n"
            '      "cluster_name": "Tên cụm ngữ cảnh",\n'
            '      "summary": "Mô tả ngắn các dấu vết thuộc cụm này",\n'
            '      "confidence": "high | medium | low",\n'
            '      "evidence_urls": ["https://..."]\n'
            "    }\n"
            "  ],\n"
            '  "inferred_entities": [\n'
            "    {\n"
            '      "label": "Tên tổ chức / shop / tài khoản / handle / vai trò / địa điểm",\n'
            '      "category": "organization | account_or_page | role | location | service | topic",\n'
            '      "confidence": "high | medium | low",\n'
            '      "reasoning": "Căn cứ trích từ dữ liệu",\n'
            '      "evidence_urls": ["https://..."]\n'
            "    }\n"
            "  ],\n"
            '  "key_findings": [\n'
            "    {\n"
            '      "title": "Tiêu đề phát hiện đáng chú ý",\n'
            '      "detail": "Nội dung suy ra được từ bài viết/tài khoản/bình luận/tài liệu",\n'
            '      "trace_type": "post | account | comment | document | listing | webpage",\n'
            '      "confidence": "high | medium | low",\n'
            '      "source_url": "https://..."\n'
            "    }\n"
            "  ],\n"
            '  "zalo_public_clues": ["Các manh mối Zalo công khai thấy trong bài viết/link nếu có (để trống [] nếu không có)"],\n'
            '  "notable_patterns": ["Mẫu lặp lại đáng chú ý"],\n'
            '  "recommended_queries": ["2-3 truy vấn Google tiếp theo (ví dụ tên shop/tổ chức hoặc từ khóa liên quan để kiểm tra vòng 2)"]\n'
            "}\n\n"
            f"DỮ LIỆU BẰNG CHỨNG ({len(evidence_payload)} kết quả có ý nghĩa):\n"
            f"{json.dumps(evidence_payload, ensure_ascii=False, indent=2)}"
        )

    async def analyze(
        self,
        phone_masked: str,
        region_code: str,
        results: list[SearchResultSchema],
        client: Optional[httpx.AsyncClient] = None,
        enrich_pages: bool = True,
    ) -> AIAnalysisSchema:
        """Analyze meaningful OSINT hits with optional page enrichment and Gemini synthesis."""
        now_iso = datetime.now(timezone.utc).isoformat()
        model = self._settings.gemini_model

        if not self._settings.enable_ai_analysis:
            return AIAnalysisSchema(
                status="unavailable",
                model=model,
                analyzed_at=now_iso,
                error_message="AI analysis is disabled in configuration (ENABLE_AI_ANALYSIS=false).",
            )

        if not self._settings.gemini_api_key:
            return AIAnalysisSchema(
                status="unavailable",
                model=model,
                analyzed_at=now_iso,
                error_message="GEMINI_API_KEY is not configured in .env.",
            )

        meaningful = select_meaningful_results(results)
        if not meaningful:
            return AIAnalysisSchema(
                status="insufficient_data",
                model=model,
                analyzed_at=now_iso,
                meaningful_hits_used=0,
                executive_summary="Chưa có đủ kết quả tìm kiếm có ý nghĩa (bài viết, tài khoản, bình luận hoặc tài liệu xác thực) để AI phân tích.",
                exposure_level="none",
                exposure_reason="Không ghi nhận dấu vết xác thực trong phiên tìm kiếm hiện tại.",
            )

        owns_client = client is None
        if owns_client:
            client = httpx.AsyncClient(follow_redirects=True, timeout=self._settings.ai_timeout_seconds)

        try:
            enriched_excerpts: dict[str, str] = {}
            if enrich_pages and owns_client:
                enriched_excerpts = await self._enricher.enrich(
                    meaningful, phone_masked=phone_masked, max_pages=5
                )

            prompt = self._build_prompt(phone_masked, region_code, meaningful, enriched_excerpts)
            endpoint = f"{_GEMINI_BASE}/{model}:generateContent"
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "temperature": 0.2,
                    "maxOutputTokens": 6144,
                },
            }
            headers = {
                "x-goog-api-key": self._settings.gemini_api_key,
                "Content-Type": "application/json",
            }

            resp = await client.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=self._settings.ai_timeout_seconds,
            )
            if resp.status_code != 200:
                err_msg = sanitize_message(f"Gemini API HTTP {resp.status_code}: {resp.text[:250]}")
                return AIAnalysisSchema(
                    status="error",
                    model=model,
                    analyzed_at=now_iso,
                    meaningful_hits_used=len(meaningful),
                    enriched_pages_used=len(enriched_excerpts),
                    error_message=err_msg,
                )

            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                return AIAnalysisSchema(
                    status="error",
                    model=model,
                    analyzed_at=now_iso,
                    meaningful_hits_used=len(meaningful),
                    enriched_pages_used=len(enriched_excerpts),
                    error_message="Gemini returned no candidates.",
                )

            parts = ((candidates[0].get("content") or {}).get("parts")) or []
            raw_text = "".join(str(p.get("text", "")) for p in parts if p.get("text"))
            parsed = _parse_gemini_json(raw_text)

            valid_urls = {r.url for r in meaningful}

            clusters = []
            for cl in parsed.get("context_clusters") or []:
                if not isinstance(cl, dict) or not cl.get("cluster_name"):
                    continue
                ev_urls = [u for u in (cl.get("evidence_urls") or []) if u in valid_urls]
                conf = cl.get("confidence", "medium")
                if conf not in ("high", "medium", "low"):
                    conf = "medium"
                clusters.append(
                    AIContextCluster(
                        cluster_name=str(cl["cluster_name"])[:120],
                        summary=str(cl.get("summary") or "")[:360],
                        confidence=conf,
                        evidence_urls=ev_urls[:6],
                    )
                )

            entities = []
            for ent in parsed.get("inferred_entities") or []:
                if not isinstance(ent, dict) or not ent.get("label"):
                    continue
                ev_urls = [u for u in (ent.get("evidence_urls") or []) if u in valid_urls]
                conf = ent.get("confidence", "medium")
                if conf not in ("high", "medium", "low"):
                    conf = "medium"
                entities.append(
                    AIInferredEntity(
                        label=str(ent["label"])[:160],
                        category=str(ent.get("category") or "context")[:40],
                        confidence=conf,
                        reasoning=str(ent.get("reasoning") or "")[:400],
                        evidence_urls=ev_urls[:5],
                    )
                )

            findings = []
            for f in parsed.get("key_findings") or []:
                if not isinstance(f, dict) or not f.get("title"):
                    continue
                src_url = f.get("source_url")
                if src_url not in valid_urls:
                    src_url = None
                conf = f.get("confidence", "medium")
                if conf not in ("high", "medium", "low"):
                    conf = "medium"
                findings.append(
                    AIKeyFinding(
                        title=str(f["title"])[:180],
                        detail=str(f.get("detail") or "")[:420],
                        trace_type=str(f.get("trace_type") or "webpage")[:32],
                        confidence=conf,
                        source_url=src_url,
                    )
                )

            exp_level = parsed.get("exposure_level", "low")
            if exp_level not in ("none", "low", "moderate", "high"):
                exp_level = "low"

            return AIAnalysisSchema(
                status="completed",
                model=model,
                analyzed_at=now_iso,
                meaningful_hits_used=len(meaningful),
                enriched_pages_used=len(enriched_excerpts),
                executive_summary=str(parsed.get("executive_summary") or "").strip(),
                exposure_level=exp_level,
                exposure_reason=str(parsed.get("exposure_reason") or "").strip(),
                context_clusters=clusters[:6],
                inferred_entities=entities[:10],
                key_findings=findings[:10],
                zalo_public_clues=[str(x)[:220] for x in (parsed.get("zalo_public_clues") or [])][:5],
                notable_patterns=[str(x)[:200] for x in (parsed.get("notable_patterns") or [])][:6],
                recommended_queries=[str(x)[:160] for x in (parsed.get("recommended_queries") or [])][:4],
            )
        except Exception as exc:
            err_msg = sanitize_message(f"AI analysis error ({type(exc).__name__}): {exc}")
            logger.warning("AI analysis failed: %s", err_msg)
            return AIAnalysisSchema(
                status="error",
                model=model,
                analyzed_at=now_iso,
                meaningful_hits_used=len(meaningful),
                error_message=err_msg,
            )
        finally:
            if owns_client and client is not None:
                await client.aclose()
