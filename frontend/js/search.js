/**
 * Search lifecycle controller: phone validation, async search launch, SSE progress, cancellation.
 */

export function initSearchController(state, callbacks) {
  const form = document.getElementById("searchForm");
  const inputModeSelect = document.getElementById("inputModeSelect");
  const regionSelect = document.getElementById("regionSelect");
  const presetSelect = document.getElementById("presetSelect");
  const searchModeSelect = document.getElementById("searchModeSelect");
  const phoneInput = document.getElementById("phoneInput");

  function syncInputModeUI() {
    const isKeyword = inputModeSelect.value === "keyword";
    if (isKeyword) {
      regionSelect.classList.add("hidden");
      phoneInput.placeholder = "Enter any keyword, username, or text...";
      phoneInput.setAttribute("aria-label", "Search keyword");
    } else {
      regionSelect.classList.remove("hidden");
      phoneInput.placeholder = "Enter phone number...";
      phoneInput.setAttribute("aria-label", "Phone number");
    }
    setFeedback("");
  }

  inputModeSelect.addEventListener("change", syncInputModeUI);
  const clearBtn = document.getElementById("clearInputBtn");
  const searchBtn = document.getElementById("searchBtn");
  const cancelBtn = document.getElementById("cancelBtn");
  const feedback = document.getElementById("validationFeedback");

  const progressSection = document.getElementById("progressSection");
  const progressStatusLabel = document.getElementById("progressStatusLabel");
  const progressNumbers = document.getElementById("progressNumbers");
  const progressBarFill = document.getElementById("progressBarFill");
  const liveSourceStatuses = document.getElementById("liveSourceStatuses");

  let activeEventSource = null;
  let pollTimer = null;
  let sourceChipMap = new Map();

  function setFeedback(message, type = "") {
    feedback.textContent = message;
    feedback.className = `feedback-line ${type}`.trim();
  }

  function updateClearButton() {
    if (phoneInput.value.trim().length > 0) {
      clearBtn.classList.remove("hidden");
    } else {
      clearBtn.classList.add("hidden");
    }
  }

  phoneInput.addEventListener("input", () => {
    updateClearButton();
    if (feedback.classList.contains("error")) {
      setFeedback("");
    }
  });

  clearBtn.addEventListener("click", () => {
    phoneInput.value = "";
    updateClearButton();
    setFeedback("");
    phoneInput.focus();
  });

  function stopStreaming() {
    if (activeEventSource) {
      activeEventSource.close();
      activeEventSource = null;
    }
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function setSearchingUI(isSearching) {
    searchBtn.disabled = isSearching;
    if (isSearching) {
      cancelBtn.classList.remove("hidden");
      cancelBtn.disabled = false;
    } else {
      cancelBtn.classList.add("hidden");
    }
  }

  function renderSourceChips(statuses) {
    liveSourceStatuses.innerHTML = "";
    sourceChipMap.clear();
    for (const s of statuses) {
      const chip = document.createElement("div");
      chip.className = "source-chip";
      const nameEl = document.createElement("span");
      nameEl.className = "source-chip-name";
      nameEl.textContent = s.source_name;

      const stateEl = document.createElement("span");
      const outcomeCls = s.outcome ? `outcome-${s.outcome}` : "";
      stateEl.className = `source-chip-state state-${s.state} ${outcomeCls}`.trim();
      stateEl.textContent = formatChipState(s);

      const tip = formatChipTitle(s);
      if (tip) chip.title = tip;

      chip.appendChild(nameEl);
      chip.appendChild(stateEl);
      liveSourceStatuses.appendChild(chip);
      sourceChipMap.set(s.source_id, { chip, stateEl, data: s });
    }
  }

  function formatChipState(s) {
    if (s.state === "running") return "SCANNING";
    if (s.state === "pending") return "QUEUED";
    if (s.state === "cancelled") return "CANCELLED";
    if (s.result_count > 0) return `FOUND (${s.result_count})`;
    if (s.state === "completed") return "0 HITS";

    const outcomeLabels = {
      rate_limited: "RATE LIMITED",
      access_forbidden: "FORBIDDEN",
      auth_required: "AUTH REQUIRED",
      captcha_required: "CAPTCHA",
      temporarily_unavailable: "UNAVAILABLE",
      not_supported: "NOT SUPPORTED",
      network_error: "NET ERROR",
      dns_error: "DNS ERROR",
      ssl_error: "SSL ERROR",
      timeout: "TIMEOUT",
      parsing_error: "PARSE ERROR",
      configuration_error: "CONFIG REQ",
      unknown_error: "ERROR",
    };
    return outcomeLabels[s.outcome] || "ERROR";
  }

  function formatChipTitle(s) {
    const parts = [];
    if (s.outcome) parts.push(`Status: ${s.outcome}`);
    if (s.diagnostics?.http_status_code) parts.push(`HTTP ${s.diagnostics.http_status_code}`);
    if (s.diagnostics?.duration_ms != null) parts.push(`${s.diagnostics.duration_ms}ms`);
    if (s.diagnostics?.exception_class) parts.push(s.diagnostics.exception_class);
    if (s.diagnostics?.provider_config_status) parts.push(`cfg=${s.diagnostics.provider_config_status}`);
    if (s.error_message) parts.push(s.error_message);
    return parts.join(" | ");
  }

  function updateChip(prog) {
    const entry = sourceChipMap.get(prog.source_id);
    if (!entry) return;
    entry.data = prog;
    const outcomeCls = prog.outcome ? `outcome-${prog.outcome}` : "";
    entry.stateEl.className = `source-chip-state state-${prog.state} ${outcomeCls}`.trim();
    entry.stateEl.textContent = formatChipState(prog);
    const tip = formatChipTitle(prog);
    if (tip) entry.chip.title = tip;
  }

  function updateProgressSummary(startedAtMs) {
    const all = Array.from(sourceChipMap.values()).map((e) => e.data);
    const total = all.length;
    const done = all.filter((s) =>
      ["completed", "failed", "cancelled"].includes(s.state)
    ).length;
    const pct = total > 0 ? Math.round((done / total) * 100) : 100;
    const elapsed = ((performance.now() - startedAtMs) / 1000).toFixed(1);

    progressBarFill.style.width = `${pct}%`;
    progressNumbers.textContent = `${done} / ${total} sources • ${elapsed}s`;
  }

  async function finalizeSession(sessionId, statusText) {
    stopStreaming();
    setSearchingUI(false);
    progressStatusLabel.textContent = statusText;
    try {
      const res = await fetch(`/api/search/${encodeURIComponent(sessionId)}`);
      if (!res.ok) return;
      const data = await res.json();
      callbacks.onResultsReady(data);
    } catch {
      setFeedback("Failed to fetch completed search results.", "error");
    }
  }

  function quickClientCheck(raw) {
    const trimmed = raw.trim();
    if (!trimmed) {
      return inputModeSelect.value === "keyword"
        ? "Please enter a keyword or text string."
        : "Please enter a phone number.";
    }
    if (inputModeSelect.value === "keyword") {
      if (trimmed.length < 2) return "Keyword must be at least 2 characters.";
      return null;
    }
    const cleaned = trimmed.replace(/[\s.\-()]/g, "");
    if (!/^\+?\d{8,15}$/.test(cleaned)) {
      return "Invalid phone format. Example: 0912345678 or +84912345678.";
    }
    return null;
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const rawPhone = phoneInput.value.trim();
    const inputMode = inputModeSelect.value || "phone";
    const clientErr = quickClientCheck(rawPhone);
    if (clientErr) {
      setFeedback(clientErr, "error");
      return;
    }

    stopStreaming();
    setFeedback(inputMode === "keyword" ? "Preparing keyword search..." : "Validating phone number...", "ok");

    try {
      const valRes = await fetch("/api/search/validate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          phone_number: rawPhone,
          region: regionSelect.value,
          input_mode: inputMode,
        }),
      });
      if (!valRes.ok) {
        const errBody = await valRes.json().catch(() => ({}));
        setFeedback(errBody.detail || "Invalid input.", "error");
        return;
      }
      const valData = await valRes.json();
      setFeedback(
        inputMode === "keyword"
          ? `Keyword accepted (${valData.phone_masked} • ${valData.variant_count} variants). Starting scan...`
          : `Validated (${valData.region_code} • ${valData.phone_masked} • ${valData.variant_count} format variants). Starting scan...`,
        "ok"
      );

      const presetCategoriesMap = {
        social_forums: ["search_engines", "social_media", "messaging", "forums"],
        academic_research: ["search_engines", "documents"],
        recruitment_docs: ["search_engines", "recruitment", "documents"],
        dev_archives: ["search_engines", "messaging", "documents"],
        all: null,
      };
      const chosenCategories = presetCategoriesMap[presetSelect.value] || null;

      const startRes = await fetch("/api/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          phone_number: rawPhone,
          region: regionSelect.value,
          input_mode: inputMode,
          categories: chosenCategories,
          include_documents: true,
          search_mode: searchModeSelect.value || "fast_grouped",
        }),
      });
      if (!startRes.ok) {
        const errBody = await startRes.json().catch(() => ({}));
        setFeedback(errBody.detail || "Unable to start search.", "error");
        return;
      }

      const startData = await startRes.json();
      state.activeSessionId = startData.session_id;
      state.lastSearchQuery = rawPhone;
      const startedAtMs = performance.now();

      setSearchingUI(true);
      progressSection.classList.remove("hidden");
      progressStatusLabel.textContent = "Scanning configured OSINT sources...";
      progressBarFill.style.width = "0%";
      progressNumbers.textContent = `0 / ${startData.total_sources} sources • 0.0s`;

      // Start SSE stream for live per-source updates
      const sse = new EventSource(`/api/search/${encodeURIComponent(startData.session_id)}/stream`);
      activeEventSource = sse;

      sse.addEventListener("snapshot", (ev) => {
        const payload = JSON.parse(ev.data);
        renderSourceChips(payload.source_statuses || []);
        updateProgressSummary(startedAtMs);
      });

      sse.addEventListener("source_update", (ev) => {
        const prog = JSON.parse(ev.data);
        updateChip(prog);
        updateProgressSummary(startedAtMs);
      });

      sse.addEventListener("session_done", (ev) => {
        const donePayload = JSON.parse(ev.data);
        const label =
          donePayload.status === "cancelled"
            ? "Search cancelled"
            : donePayload.status === "failed"
            ? "Search failed"
            : "Search completed";
        finalizeSession(startData.session_id, label);
      });

      sse.onerror = () => {
        // Fallback polling if SSE closes early
        if (sse) sse.close();
      };

      // Safety polling timer (checks completion + updates timer)
      pollTimer = setInterval(async () => {
        updateProgressSummary(startedAtMs);
        try {
          const stRes = await fetch(`/api/search/${encodeURIComponent(startData.session_id)}/status`);
          if (!stRes.ok) return;
          const st = await stRes.json();
          if (sourceChipMap.size === 0 && st.source_statuses?.length) {
            renderSourceChips(st.source_statuses);
          } else {
            for (const s of st.source_statuses || []) {
              updateChip(s);
            }
          }
          progressBarFill.style.width = `${st.progress_percent}%`;
          progressNumbers.textContent = `${st.completed_sources} / ${st.total_sources} sources • ${st.elapsed_seconds.toFixed(1)}s`;
          if (["completed", "cancelled", "failed"].includes(st.status)) {
            const label =
              st.status === "cancelled"
                ? "Search cancelled"
                : st.status === "failed"
                ? "Search failed"
                : "Search completed";
            finalizeSession(startData.session_id, label);
          }
        } catch {
          // Ignore transient poll errors
        }
      }, 1200);
    } catch {
      setFeedback("Network error communicating with PhoneScope backend.", "error");
      setSearchingUI(false);
    }
  });

  cancelBtn.addEventListener("click", async () => {
    if (!state.activeSessionId) return;
    cancelBtn.disabled = true;
    progressStatusLabel.textContent = "Cancelling search...";
    try {
      await fetch(`/api/search/${encodeURIComponent(state.activeSessionId)}/cancel`, {
        method: "POST",
      });
    } catch {
      // Handled by poll/SSE
    }
  });
}
