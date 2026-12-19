/**
 * Document Discovery view controller (POST /api/document-search).
 */

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML;
}

function relevanceBadgeClass(label) {
  if (label === "High document relevance") return "badge-success";
  if (label === "Partial document relevance") return "badge-accent";
  return "badge-warning";
}

function verificationBadgeClass(status) {
  if (status === "verified") return "badge-success";
  if (status === "partial_match") return "badge-accent";
  if (status === "unverified") return "badge-warning";
  return "badge-danger";
}

export function initDocumentDiscoveryController() {
  const form = document.getElementById("docSearchForm");
  const queryInput = document.getElementById("docQueryInput");
  const contextInput = document.getElementById("docContextInput");
  const domainsInput = document.getElementById("docDomainsInput");
  const searchBtn = document.getElementById("docSearchBtn");
  const feedback = document.getElementById("docFeedback");
  const resultsWrap = document.getElementById("docResultsContainer");
  const overviewBox = document.getElementById("docOverviewGrid");
  const providerBar = document.getElementById("docProviderStatuses");
  const docList = document.getElementById("docResultsList");

  if (!form) return;

  function setFeedback(msg, type = "") {
    feedback.textContent = msg;
    feedback.className = `feedback-line ${type}`.trim();
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const query = queryInput.value.trim();
    if (query.length < 2) {
      setFeedback("Please enter at least 2 characters for document search.", "error");
      return;
    }

    const context = contextInput.value.trim() || null;
    const rawDomains = domainsInput.value.trim();
    const domains = rawDomains
      ? rawDomains
          .split(",")
          .map((d) => d.trim())
          .filter(Boolean)
      : null;

    searchBtn.disabled = true;
    setFeedback("Searching and scoring public documents...", "ok");

    try {
      const res = await fetch("/api/document-search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          query,
          context,
          domains,
          max_results: 25,
          include_unaccented_variant: true,
        }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        setFeedback(err.detail || "Document search failed.", "error");
        return;
      }
      const data = await res.json();
      setFeedback(
        `Ranked ${data.total_results} documents in ${data.duration_seconds.toFixed(2)}s (${data.duplicate_count} duplicates merged).`,
        "ok"
      );
      renderDocumentResults(data);
    } catch {
      setFeedback("Network error communicating with /api/document-search.", "error");
    } finally {
      searchBtn.disabled = false;
    }
  });

  function renderDocumentResults(data) {
    resultsWrap.classList.remove("hidden");

    const kpis = [
      { label: "Total Ranked", value: data.total_results, accent: true },
      { label: "Duplicates Merged", value: data.duplicate_count },
      { label: "Queries Executed", value: (data.queries_executed || []).length },
      { label: "Duration", value: `${data.duration_seconds.toFixed(2)}s` },
    ];
    overviewBox.innerHTML = kpis
      .map(
        (k) => `
      <div class="kpi-box">
        <div class="kpi-label">${escapeHtml(k.label)}</div>
        <div class="kpi-value ${k.accent ? "accent" : ""}">${escapeHtml(String(k.value))}</div>
      </div>`
      )
      .join("");

    providerBar.innerHTML = (data.provider_statuses || [])
      .map((p) => {
        const cls = p.status === "available" || p.status === "no_results" ? "state-completed" : "state-failed";
        return `
        <div class="source-chip" title="${escapeHtml(p.error_message || p.status)}">
          <span class="source-chip-name">${escapeHtml(p.provider_name)}</span>
          <span class="source-chip-state ${cls}">${escapeHtml(p.status.toUpperCase())} (${p.result_count})</span>
        </div>`;
      })
      .join("");

    docList.innerHTML = "";
    if (!data.results || data.results.length === 0) {
      docList.innerHTML = `<div class="panel empty-state">No public documents matched the search criteria.</div>`;
      return;
    }

    for (const doc of data.results) {
      const card = document.createElement("article");
      card.className = "result-card doc-card";
      const collectedStr = new Date(doc.collected_at).toLocaleString();
      const pubDate = doc.publication_date ? `<span>Pub Date: ${escapeHtml(doc.publication_date)}</span>` : "";
      const also =
        doc.also_found_in && doc.also_found_in.length
          ? `<span>Also via: ${escapeHtml(doc.also_found_in.join(", "))}</span>`
          : "";
      const ex = doc.score_explanation;

      card.innerHTML = `
        <div class="result-card-header">
          <div class="result-source-info">
            <div class="doc-score-pill">${escapeHtml(doc.relevance_score.toFixed(1))}</div>
            <div class="result-source-text">
              <span class="result-website">${escapeHtml(doc.provider)}</span>
              <span class="result-domain">${escapeHtml(doc.domain)}</span>
            </div>
          </div>
          <div class="result-badges">
            <span class="badge ${relevanceBadgeClass(doc.relevance_label)}">${escapeHtml(doc.relevance_label)}</span>
            <span class="badge ${verificationBadgeClass(doc.verification_status)}">${escapeHtml(doc.verification_status)}</span>
            ${doc.is_institutional_source ? `<span class="badge badge-muted">Institutional</span>` : ""}
          </div>
        </div>
        <h3 class="result-title">${escapeHtml(doc.title)}</h3>
        <div class="result-url">${escapeHtml(doc.url)}</div>
        <p class="result-snippet">${escapeHtml(doc.snippet || "No snippet provided by search engine.")}</p>
        <div class="doc-breakdown">
          <div class="doc-metric" title="${escapeHtml(ex.text_match_explanation)}">
            <span class="doc-metric-label">Text Match (T • 35%)</span>
            <span class="doc-metric-val">${doc.text_match_score.toFixed(0)}</span>
            <span class="doc-metric-desc">${escapeHtml(ex.text_match_explanation)}</span>
          </div>
          <div class="doc-metric" title="${escapeHtml(ex.context_explanation)}">
            <span class="doc-metric-label">Context (C • 30%)</span>
            <span class="doc-metric-val">${doc.context_score.toFixed(0)}</span>
            <span class="doc-metric-desc">${escapeHtml(ex.context_explanation)}</span>
          </div>
          <div class="doc-metric" title="${escapeHtml(ex.completeness_explanation)}">
            <span class="doc-metric-label">Completeness (K • 20%)</span>
            <span class="doc-metric-val">${doc.completeness_score.toFixed(0)}</span>
            <span class="doc-metric-desc">${escapeHtml(ex.completeness_explanation)}</span>
          </div>
          <div class="doc-metric" title="${escapeHtml(ex.source_quality_explanation)}">
            <span class="doc-metric-label">Source Quality (S • 15%)</span>
            <span class="doc-metric-val">${doc.source_quality_score.toFixed(0)}</span>
            <span class="doc-metric-desc">${escapeHtml(ex.source_quality_explanation)}</span>
          </div>
        </div>
        <div class="result-footer">
          <div class="result-meta-left">
            <span>Collected: ${escapeHtml(collectedStr)}</span>
            ${pubDate}
            ${also}
          </div>
          <a
            href="${escapeHtml(doc.url)}"
            target="_blank"
            rel="noopener noreferrer"
            class="btn btn-secondary btn-sm"
          >
            OPEN DOCUMENT
          </a>
        </div>
      `;
      docList.appendChild(card);
    }
  }
}
