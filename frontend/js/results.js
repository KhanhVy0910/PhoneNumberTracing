/**
 * Search results renderer: Overview KPIs, Category filters, Sorting, Cards, and Export.
 */

const CATEGORY_LABELS = {
  all: "All Results",
  search_engines: "Search Engines",
  social_media: "Social Media",
  messaging: "Messaging",
  recruitment: "Recruitment",
  documents: "Documents",
  forums: "Forums",
  classifieds: "Classifieds",
  other: "Other",
};

const MATCH_LABELS = {
  exact: { text: "Exact Match", cls: "badge-success" },
  format: { text: "Format Match", cls: "badge-accent" },
  contextual: { text: "Contextual Match", cls: "badge-warning" },
  indirect: { text: "Indirect Match", cls: "badge-muted" },
};

const VERIFY_LABELS = {
  verified: { text: "Verified", cls: "badge-success" },
  unverified: { text: "Unverified", cls: "badge-warning" },
  not_accessible: { text: "Not Accessible", cls: "badge-danger" },
  failed: { text: "Failed", cls: "badge-danger" },
};

const TRACE_TYPE_LABELS = {
  post: { text: "Post", cls: "badge-accent" },
  account: { text: "Account", cls: "badge-accent" },
  comment: { text: "Comment", cls: "badge-warning" },
  document: { text: "Document", cls: "badge-muted" },
  listing: { text: "Listing", cls: "badge-muted" },
  webpage: { text: "Webpage", cls: "badge-muted" },
};

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML;
}

export function initResultsController(state) {
  const resultsSection = document.getElementById("resultsSection");
  const overviewGrid = document.getElementById("overviewGrid");
  const categoryFilters = document.getElementById("categoryFilters");
  const traceTypeFilter = document.getElementById("traceTypeFilter");
  const sortSelect = document.getElementById("sortSelect");
  const resultsList = document.getElementById("resultsList");
  const emptyResultsBox = document.getElementById("emptyResultsBox");
  const exportJsonBtn = document.getElementById("exportJsonBtn");
  const exportCsvBtn = document.getElementById("exportCsvBtn");
  const aiPanel = document.getElementById("aiPanel");
  const aiModelBadge = document.getElementById("aiModelBadge");
  const aiExposureBadge = document.getElementById("aiExposureBadge");
  const aiReanalyzeBtn = document.getElementById("aiReanalyzeBtn");
  const aiBody = document.getElementById("aiBody");

  aiReanalyzeBtn.addEventListener("click", () => {
    if (state.sessionData) {
      runAIAnalysis(state.sessionData.session_id, true);
    }
  });

  traceTypeFilter.addEventListener("change", () => {
    state.filterTraceType = traceTypeFilter.value;
    if (state.sessionData) renderCards();
  });

  sortSelect.addEventListener("change", () => {
    state.sortBy = sortSelect.value;
    if (state.sessionData) renderCards();
  });

  async function triggerExport(format) {
    if (!state.sessionData) return;
    const res = await fetch("/api/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: state.sessionData.session_id,
        format,
        category: state.filterCategory === "all" ? null : state.filterCategory,
        sort_by: state.sortBy,
      }),
    });
    if (!res.ok) return;
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `phonescope_${state.sessionData.session_id}.${format}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  exportJsonBtn.addEventListener("click", () => triggerExport("json"));
  exportCsvBtn.addEventListener("click", () => triggerExport("csv"));

  function renderOverview(overview) {
    const items = [
      { label: "Phone (Masked)", value: overview.phone_masked, accent: true },
      { label: "Total Sources", value: overview.total_sources },
      { label: "Sources Searched", value: overview.sources_searched },
      { label: "With Results", value: overview.sources_with_results, accent: true },
      { label: "Total Results", value: overview.total_results, accent: true },
      { label: "Duplicates Merged", value: overview.duplicate_results },
      { label: "Failed / Restricted", value: overview.failed_sources },
      { label: "Duration", value: `${overview.search_duration_seconds.toFixed(2)}s` },
    ];
    overviewGrid.innerHTML = items
      .map(
        (kpi) => `
        <div class="kpi-box">
          <div class="kpi-label">${escapeHtml(kpi.label)}</div>
          <div class="kpi-value ${kpi.accent ? "accent" : ""}">${escapeHtml(String(kpi.value))}</div>
        </div>`
      )
      .join("");
  }

  function renderFilters(results) {
    const counts = { all: results.length };
    for (const r of results) {
      counts[r.category] = (counts[r.category] || 0) + 1;
    }

    const keys = [
      "all",
      "social_media",
      "messaging",
      "recruitment",
      "documents",
      "forums",
      "classifieds",
      "search_engines",
      "other",
    ];

    categoryFilters.innerHTML = "";
    for (const key of keys) {
      const count = counts[key] || 0;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `filter-pill ${state.filterCategory === key ? "active" : ""}`;
      btn.textContent = `${CATEGORY_LABELS[key] || key} (${count})`;
      btn.addEventListener("click", () => {
        state.filterCategory = key;
        renderFilters(results);
        renderCards();
      });
      categoryFilters.appendChild(btn);
    }
  }

  function sortItems(items) {
    const copy = [...items];
    if (state.sortBy === "newest") {
      return copy.sort((a, b) => b.collected_at.localeCompare(a.collected_at));
    }
    if (state.sortBy === "website") {
      return copy.sort((a, b) => a.source_name.localeCompare(b.source_name));
    }
    const vRank = { verified: 0, unverified: 1, not_accessible: 2, failed: 3 };
    const mRank = { exact: 0, format: 1, contextual: 2, indirect: 3 };
    return copy.sort(
      (a, b) =>
        (vRank[a.verification_status] ?? 9) - (vRank[b.verification_status] ?? 9) ||
        (mRank[a.match_type] ?? 9) - (mRank[b.match_type] ?? 9)
    );
  }

  function renderCards() {
    const allResults = state.sessionData?.results || [];
    const filtered = allResults.filter((r) => {
      const catOk = state.filterCategory === "all" || r.category === state.filterCategory;
      const typeOk =
        !state.filterTraceType ||
        state.filterTraceType === "all" ||
        (r.trace_type || "webpage") === state.filterTraceType;
      return catOk && typeOk;
    });

    const sorted = sortItems(filtered);
    resultsList.innerHTML = "";

    if (sorted.length === 0) {
      emptyResultsBox.classList.remove("hidden");
      return;
    }
    emptyResultsBox.classList.add("hidden");

    for (const item of sorted) {
      const matchMeta = MATCH_LABELS[item.match_type] || { text: item.match_type, cls: "badge-muted" };
      const verifyMeta = VERIFY_LABELS[item.verification_status] || { text: item.verification_status, cls: "badge-muted" };
      const traceMeta = TRACE_TYPE_LABELS[item.trace_type] || TRACE_TYPE_LABELS.webpage;
      const catLabel = CATEGORY_LABELS[item.category] || item.category;
      const collectedStr = new Date(item.collected_at).toLocaleString();
      const alsoFound =
        item.also_found_in && item.also_found_in.length
          ? `<span>Also via: ${escapeHtml(item.also_found_in.join(", "))}</span>`
          : "";

      const card = document.createElement("article");
      card.className = "result-card";
      card.innerHTML = `
        <div class="result-card-header">
          <div class="result-source-info">
            <img
              class="favicon-img"
              src="${escapeHtml(item.favicon_url || "")}"
              alt=""
              loading="lazy"
              onerror="this.style.visibility='hidden'"
            />
            <div class="result-source-text">
              <span class="result-website">${escapeHtml(item.source_name)}</span>
              <span class="result-domain">${escapeHtml(item.domain)}</span>
            </div>
          </div>
          <div class="result-badges">
            <span class="badge ${traceMeta.cls}">${escapeHtml(traceMeta.text)}</span>
            <span class="badge badge-muted">${escapeHtml(catLabel)}</span>
            <span class="badge ${matchMeta.cls}">${escapeHtml(matchMeta.text)}</span>
            <span class="badge ${verifyMeta.cls}">${escapeHtml(verifyMeta.text)}</span>
          </div>
        </div>
        <h3 class="result-title">${escapeHtml(item.title)}</h3>
        <div class="result-url">${escapeHtml(item.url)}</div>
        <p class="result-snippet">${escapeHtml(item.snippet || "No snippet preview available.")}</p>
        <div class="result-footer">
          <div class="result-meta-left">
            <span>Collected: ${escapeHtml(collectedStr)}</span>
            ${alsoFound}
          </div>
          <a
            href="${escapeHtml(item.url)}"
            target="_blank"
            rel="noopener noreferrer"
            class="btn btn-secondary btn-sm"
          >
            OPEN SOURCE
          </a>
        </div>
      `;
      resultsList.appendChild(card);
    }
  }

  function renderAIAnalysis(ai) {
    aiPanel.classList.remove("hidden");
    aiModelBadge.textContent = ai.model || "gemini-3.5-flash-lite";

    const expClsMap = {
      none: "badge-muted",
      low: "badge-accent",
      moderate: "badge-warning",
      high: "badge-danger",
    };

    if (ai.status === "unavailable" || ai.status === "error") {
      aiExposureBadge.className = "badge badge-warning";
      aiExposureBadge.textContent = ai.status.toUpperCase();
      aiBody.innerHTML = `<p class="ai-subreason">${escapeHtml(ai.error_message || "AI analysis unavailable.")}</p>`;
      return;
    }

    if (ai.status === "insufficient_data") {
      aiExposureBadge.className = "badge badge-muted";
      aiExposureBadge.textContent = "NO SIGNAL";
      aiBody.innerHTML = `<p class="ai-summary">${escapeHtml(ai.executive_summary)}</p>`;
      return;
    }

    aiExposureBadge.className = `badge ${expClsMap[ai.exposure_level] || "badge-accent"}`;
    const enrichedInfo = ai.enriched_pages_used ? ` • ${ai.enriched_pages_used} PAGES READ` : "";
    aiExposureBadge.textContent = `EXPOSURE: ${(ai.exposure_level || "low").toUpperCase()} (${
      ai.meaningful_hits_used || 0
    } HITS${enrichedInfo})`;

    const clustersHtml = (ai.context_clusters || []).length
      ? `<div class="ai-subbox">
          <h3 class="ai-subbox-title">Context Clusters</h3>
          ${ai.context_clusters
            .map(
              (cl) => `
            <div class="ai-item">
              <div class="ai-item-head">
                <span>${escapeHtml(cl.cluster_name)}</span>
                <span class="badge badge-muted">${escapeHtml(cl.confidence)}</span>
              </div>
              <p class="ai-item-detail">${escapeHtml(cl.summary)}</p>
              <div class="ai-evidence-links">
                ${(cl.evidence_urls || [])
                  .map(
                    (u, idx) =>
                      `<a class="ai-evidence-link" href="${escapeHtml(u)}" target="_blank" rel="noopener noreferrer">[Source ${
                        idx + 1
                      }]</a>`
                  )
                  .join("")}
              </div>
            </div>`
            )
            .join("")}
        </div>`
      : "";

    const zaloHtml = (ai.zalo_public_clues || []).length
      ? `<div class="ai-subbox">
          <h3 class="ai-subbox-title">Zalo Public Web Clues</h3>
          <ul class="ai-list">${ai.zalo_public_clues.map((z) => `<li>${escapeHtml(z)}</li>`).join("")}</ul>
        </div>`
      : "";

    const entitiesHtml = (ai.inferred_entities || []).length
      ? ai.inferred_entities
          .map(
            (ent) => `
          <div class="ai-item">
            <div class="ai-item-head">
              <span>${escapeHtml(ent.label)}</span>
              <span class="badge badge-muted">${escapeHtml(ent.category)} • ${escapeHtml(ent.confidence)}</span>
            </div>
            <p class="ai-item-detail">${escapeHtml(ent.reasoning)}</p>
            <div class="ai-evidence-links">
              ${(ent.evidence_urls || [])
                .map(
                  (u, idx) =>
                    `<a class="ai-evidence-link" href="${escapeHtml(u)}" target="_blank" rel="noopener noreferrer">[Evidence ${idx + 1}]</a>`
                )
                .join("")}
            </div>
          </div>`
          )
          .join("")
      : `<p class="ai-subreason">Chưa trích xuất được thực thể nổi bật nào.</p>`;

    const findingsHtml = (ai.key_findings || []).length
      ? ai.key_findings
          .map(
            (f) => `
          <div class="ai-item">
            <div class="ai-item-head">
              <span>${escapeHtml(f.title)}</span>
              <span class="badge badge-muted">${escapeHtml(f.trace_type)} • ${escapeHtml(f.confidence)}</span>
            </div>
            <p class="ai-item-detail">${escapeHtml(f.detail)}</p>
            ${
              f.source_url
                ? `<a class="ai-evidence-link" href="${escapeHtml(f.source_url)}" target="_blank" rel="noopener noreferrer">Open Evidence</a>`
                : ""
            }
          </div>`
          )
          .join("")
      : `<p class="ai-subreason">Không có phát hiện bổ sung.</p>`;

    const patternsHtml = (ai.notable_patterns || []).length
      ? `<div class="ai-subbox"><h3 class="ai-subbox-title">Notable Patterns</h3><ul class="ai-list">${ai.notable_patterns
          .map((p) => `<li>${escapeHtml(p)}</li>`)
          .join("")}</ul></div>`
      : "";

    const queriesHtml = (ai.recommended_queries || []).length
      ? `<div class="ai-subbox"><h3 class="ai-subbox-title">1-Click Follow-up Queries</h3>${ai.recommended_queries
          .map(
            (q) => `
          <div class="followup-row">
            <span class="followup-query">${escapeHtml(q)}</span>
            <button type="button" class="btn btn-secondary btn-sm followup-btn" data-query="${escapeHtml(q)}">
              Run Follow-up
            </button>
          </div>`
          )
          .join("")}</div>`
      : "";

    aiBody.innerHTML = `
      <div>
        <p class="ai-summary">${escapeHtml(ai.executive_summary)}</p>
        ${ai.exposure_reason ? `<p class="ai-subreason">${escapeHtml(ai.exposure_reason)}</p>` : ""}
      </div>
      ${clustersHtml}
      ${zaloHtml}
      <div class="ai-columns">
        <div class="ai-subbox">
          <h3 class="ai-subbox-title">Inferred Entities &amp; Contexts</h3>
          ${entitiesHtml}
        </div>
        <div class="ai-subbox">
          <h3 class="ai-subbox-title">Key Findings (Posts / Accounts / Comments)</h3>
          ${findingsHtml}
        </div>
      </div>
      ${patternsHtml || queriesHtml ? `<div class="ai-columns">${patternsHtml}${queriesHtml}</div>` : ""}
      <p class="ai-caveat">${escapeHtml(ai.caveats || "")}</p>
    `;

    for (const btn of aiBody.querySelectorAll(".followup-btn")) {
      btn.addEventListener("click", async () => {
        if (!state.sessionData) return;
        const q = btn.getAttribute("data-query");
        btn.disabled = true;
        btn.textContent = "Running...";
        try {
          const res = await fetch(
            `/api/search/${encodeURIComponent(state.sessionData.session_id)}/followup`,
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ query: q }),
            }
          );
          if (!res.ok) throw new Error("Follow-up failed");
          const data = await res.json();
          if (data.added_count > 0 && Array.isArray(data.new_results)) {
            state.sessionData.results = [...data.new_results, ...(state.sessionData.results || [])];
            state.sessionData.overview.total_results = state.sessionData.results.length;
            renderOverview(state.sessionData.overview);
            renderFilters(state.sessionData.results);
            renderCards();
          }
          btn.textContent = `Added (${data.added_count})`;
        } catch {
          btn.textContent = "Failed";
          btn.disabled = false;
        }
      });
    }
  }

  async function runAIAnalysis(sessionId, forceRefresh = false) {
    aiPanel.classList.remove("hidden");
    aiExposureBadge.className = "badge badge-accent";
    aiExposureBadge.textContent = "ANALYZING...";
    aiReanalyzeBtn.disabled = true;
    aiBody.innerHTML = `<p class="ai-subreason">Đang phân tích các kết quả có ý nghĩa bằng Gemini 3.5 Flash Lite...</p>`;
    try {
      const res = await fetch(`/api/search/${encodeURIComponent(sessionId)}/analyze`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ force_refresh: forceRefresh }),
      });
      if (!res.ok) throw new Error("AI request failed");
      const ai = await res.json();
      if (state.sessionData && state.sessionData.session_id === sessionId) {
        state.sessionData.ai_analysis = ai;
      }
      renderAIAnalysis(ai);
    } catch {
      aiExposureBadge.className = "badge badge-danger";
      aiExposureBadge.textContent = "AI ERROR";
      aiBody.innerHTML = `<p class="ai-subreason">Không thể gọi AI synthesis lúc này.</p>`;
    } finally {
      aiReanalyzeBtn.disabled = false;
    }
  }

  return {
    renderSession(sessionData) {
      state.filterCategory = "all";
      state.filterTraceType = "all";
      traceTypeFilter.value = "all";
      resultsSection.classList.remove("hidden");
      renderOverview(sessionData.overview);
      renderFilters(sessionData.results || []);
      renderCards();
      if (sessionData.ai_analysis) {
        renderAIAnalysis(sessionData.ai_analysis);
      } else if ((sessionData.results || []).length > 0) {
        runAIAnalysis(sessionData.session_id, false);
      } else {
        aiPanel.classList.add("hidden");
      }
    },
  };
}
