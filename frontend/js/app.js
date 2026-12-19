/**
 * PhoneScope Application Controller (Single-Page Dashboard)
 */

import { initSearchController } from "/js/search.js?v=20261222";
import { initResultsController } from "/js/results.js?v=20261222";
import { initDocumentDiscoveryController } from "/js/documents.js?v=20261222";
import { initFacebookOcrController } from "/js/facebook_ocr.js?v=20261222";

const state = {
  sources: [],
  activeSessionId: null,
  sessionData: null,
  lastSearchQuery: "",
  filterCategory: "all",
  sortBy: "relevance",
};

const els = {
  backendStatus: document.getElementById("backendStatus"),
  toggleHistoryBtn: document.getElementById("toggleHistoryBtn"),
  closeHistoryBtn: document.getElementById("closeHistoryBtn"),
  historyPanel: document.getElementById("historyPanel"),
  historyList: document.getElementById("historyList"),
  toggleSourcesBtn: document.getElementById("toggleSourcesBtn"),
  closeRegistryBtn: document.getElementById("closeRegistryBtn"),
  enabledSourcesCount: document.getElementById("enabledSourcesCount"),
  totalSourcesCount: document.getElementById("totalSourcesCount"),
  sourceRegistryPanel: document.getElementById("sourceRegistryPanel"),
  registryCategoryFilter: document.getElementById("registryCategoryFilter"),
  sourceRegistryGrid: document.getElementById("sourceRegistryGrid"),
};

function statusBadgeClass(status) {
  switch (status) {
    case "integrated":
    case "available":
    case "no_results":
      return "badge-success";
    case "configuration_error":
    case "auth_required":
    case "captcha_required":
    case "rate_limited":
      return "badge-warning";
    case "access_forbidden":
    case "timeout":
    case "temporarily_unavailable":
    case "network_error":
    case "dns_error":
    case "ssl_error":
    case "parsing_error":
    case "unknown_error":
      return "badge-danger";
    default:
      return "badge-muted";
  }
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML;
}

async function checkHealth() {
  try {
    const res = await fetch("/api/health");
    if (!res.ok) throw new Error("Health check failed");
    const data = await res.json();
    els.backendStatus.textContent = `Online • v${data.version}`;
    els.backendStatus.className = "status-pill status-ok";
  } catch {
    els.backendStatus.textContent = "Backend Offline";
    els.backendStatus.className = "status-pill status-err";
  }
}

function updateSourceCounters() {
  const enabled = state.sources.filter((s) => s.enabled).length;
  els.enabledSourcesCount.textContent = String(enabled);
  els.totalSourcesCount.textContent = String(state.sources.length);
}

function renderRegistry() {
  const filter = els.registryCategoryFilter.value;
  const list =
    filter === "all"
      ? state.sources
      : state.sources.filter((s) => s.category === filter);

  els.sourceRegistryGrid.innerHTML = "";
  for (const src of list) {
    const card = document.createElement("div");
    card.className = "registry-card";
    card.innerHTML = `
      <div class="registry-card-top">
        <div>
          <div class="registry-name">${escapeHtml(src.name)}</div>
          <div class="registry-domain">${escapeHtml(src.domain)}</div>
        </div>
        <label class="toggle-switch">
          <input type="checkbox" data-source-id="${escapeHtml(src.id)}" ${src.enabled ? "checked" : ""} />
          <span>${src.enabled ? "ON" : "OFF"}</span>
        </label>
      </div>
      <div class="registry-meta">
        <span class="badge ${statusBadgeClass(src.status)}">${escapeHtml(src.status)}</span>
        <span class="badge badge-muted">${escapeHtml(src.priority)}</span>
        <span class="badge badge-muted">${escapeHtml(src.integration_method)}</span>
      </div>
      <div class="registry-desc">${escapeHtml(src.description)}</div>
    `;

    const checkbox = card.querySelector("input[type='checkbox']");
    checkbox.addEventListener("change", async (e) => {
      const enabled = e.target.checked;
      e.target.disabled = true;
      try {
        const res = await fetch(`/api/sources/${encodeURIComponent(src.id)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled }),
        });
        if (!res.ok) throw new Error("Failed to toggle source");
        const updated = await res.json();
        src.enabled = updated.enabled;
        e.target.nextElementSibling.textContent = updated.enabled ? "ON" : "OFF";
        updateSourceCounters();
      } catch {
        e.target.checked = !enabled;
      } finally {
        e.target.disabled = false;
      }
    });

    els.sourceRegistryGrid.appendChild(card);
  }
}

export async function loadSources() {
  try {
    const res = await fetch("/api/sources");
    if (!res.ok) return;
    state.sources = await res.json();
    updateSourceCounters();
    renderRegistry();
  } catch {
    // Handled by backend health indicator
  }
}

function initRegistryPanel() {
  els.toggleSourcesBtn.addEventListener("click", () => {
    const hidden = els.sourceRegistryPanel.classList.toggle("hidden");
    els.toggleSourcesBtn.setAttribute("aria-expanded", String(!hidden));
  });
  els.closeRegistryBtn.addEventListener("click", () => {
    els.sourceRegistryPanel.classList.add("hidden");
    els.toggleSourcesBtn.setAttribute("aria-expanded", "false");
  });
  els.registryCategoryFilter.addEventListener("change", renderRegistry);
}

async function loadHistory(resultsCtrl) {
  try {
    const res = await fetch("/api/sessions?limit=15");
    if (!res.ok) return;
    const sessions = await res.json();
    els.historyList.innerHTML = "";
    if (!sessions.length) {
      els.historyList.innerHTML = `<div class="muted">No past scans recorded yet.</div>`;
      return;
    }
    for (const s of sessions) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "history-item";
      const expBadge = s.exposure_level
        ? `<span class="badge badge-accent">${escapeHtml(s.exposure_level)}</span>`
        : "";
      btn.innerHTML = `
        <div class="history-top">
          <span class="mono">${escapeHtml(s.phone_masked)} (${escapeHtml(s.region_code)})</span>
          ${expBadge}
        </div>
        <div class="history-meta">${escapeHtml(String(s.total_results))} hits • ${escapeHtml(
          new Date(s.created_at).toLocaleString()
        )}</div>
      `;
      btn.addEventListener("click", async () => {
        const sRes = await fetch(`/api/search/${encodeURIComponent(s.session_id)}`);
        if (!sRes.ok) return;
        const data = await sRes.json();
        state.activeSessionId = data.session_id;
        state.sessionData = data;
        resultsCtrl.renderSession(data);
        fbOcrCtrl.syncFromSession(data);
        els.historyPanel.classList.add("hidden");
        els.toggleHistoryBtn.setAttribute("aria-expanded", "false");
      });
      els.historyList.appendChild(btn);
    }
  } catch {
    // Ignore history load errors
  }
}

function initHistoryPanel(resultsCtrl) {
  els.toggleHistoryBtn.addEventListener("click", async () => {
    const hidden = els.historyPanel.classList.toggle("hidden");
    els.toggleHistoryBtn.setAttribute("aria-expanded", String(!hidden));
    if (!hidden) {
      await loadHistory(resultsCtrl);
    }
  });
  els.closeHistoryBtn.addEventListener("click", () => {
    els.historyPanel.classList.add("hidden");
    els.toggleHistoryBtn.setAttribute("aria-expanded", "false");
  });
}

function initViewSwitcher() {
  const viewOsintBtn = document.getElementById("viewOsintBtn");
  const viewDocsBtn = document.getElementById("viewDocsBtn");
  const osintHero = document.getElementById("osintHeroSection");
  const progressSec = document.getElementById("progressSection");
  const resultsSec = document.getElementById("resultsSection");
  const docView = document.getElementById("documentDiscoveryView");

  function switchTo(mode) {
    const isDocs = mode === "docs";
    viewOsintBtn.classList.toggle("active", !isDocs);
    viewDocsBtn.classList.toggle("active", isDocs);
    viewOsintBtn.setAttribute("aria-selected", String(!isDocs));
    viewDocsBtn.setAttribute("aria-selected", String(isDocs));

    osintHero.classList.toggle("hidden", isDocs);
    docView.classList.toggle("hidden", !isDocs);
    if (isDocs) {
      progressSec.classList.add("hidden");
      resultsSec.classList.add("hidden");
    } else if (state.sessionData) {
      resultsSec.classList.remove("hidden");
    }
  }

  viewOsintBtn?.addEventListener("click", () => switchTo("osint"));
  viewDocsBtn?.addEventListener("click", () => switchTo("docs"));
}

document.addEventListener("DOMContentLoaded", async () => {
  initViewSwitcher();
  initRegistryPanel();
  const resultsCtrl = initResultsController(state);
  const fbOcrCtrl = initFacebookOcrController(state);
  initHistoryPanel(resultsCtrl);
  initDocumentDiscoveryController();
  initSearchController(state, {
    onResultsReady: (sessionData) => {
      state.sessionData = sessionData;
      resultsCtrl.renderSession(sessionData);
      fbOcrCtrl.syncFromSession(sessionData);
      loadSources();
      loadHistory(resultsCtrl);
    },
  });

  await Promise.all([checkHealth(), loadSources()]);
});
