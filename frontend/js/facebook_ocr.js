/**
 * Facebook-only Image OCR & Text Matching UI Controller.
 * Strictly limits OCR scanning to eligible Facebook public results and explicit user uploads.
 */

function escapeHtml(text) {
  if (text == null) return "";
  return String(text)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

const OCR_STATUS_META = {
  MATCHED: { label: "MATCHED", cls: "badge-success" },
  PARTIAL_MATCH: { label: "PARTIAL MATCH", cls: "badge-warning" },
  NO_MATCH: { label: "NO MATCH", cls: "badge-muted" },
  OCR_FAILED: { label: "OCR FAILED", cls: "badge-danger" },
  UNSUPPORTED_IMAGE: { label: "UNSUPPORTED IMAGE", cls: "badge-danger" },
  IMAGE_UNAVAILABLE: { label: "IMAGE UNAVAILABLE", cls: "badge-warning" },
};

const STORAGE_KEY = "phonescope_fb_ocr_enabled";

export function initFacebookOcrController(state) {
  const panel = document.getElementById("facebookOcrPanel");
  const toggleEl = document.getElementById("fbOcrEnabledToggle");
  const statusBadge = document.getElementById("fbOcrStatusBadge");
  const queryInput = document.getElementById("fbOcrQueryInput");
  const postUrlInput = document.getElementById("fbOcrPostUrlInput");
  const imageUrlInput = document.getElementById("fbOcrImageUrlInput");
  const fileInput = document.getElementById("fbOcrFileInput");
  const runBtn = document.getElementById("fbOcrRunBtn");
  const feedbackEl = document.getElementById("fbOcrFeedback");
  const summaryRow = document.getElementById("fbOcrSummaryRow");
  const resultsList = document.getElementById("fbOcrResultsList");

  if (!panel || !toggleEl || !runBtn) {
    return { syncFromSession() {} };
  }

  // Restore saved Facebook-only OCR toggle state (default ON)
  const savedToggle = localStorage.getItem(STORAGE_KEY);
  toggleEl.checked = savedToggle === null ? true : savedToggle === "true";

  function updateToggleUI() {
    const enabled = toggleEl.checked;
    statusBadge.textContent = enabled ? "FACEBOOK-ONLY ON" : "DISABLED";
    statusBadge.className = `badge ${enabled ? "badge-accent" : "badge-muted"}`;
    runBtn.disabled = !enabled;
    if (!enabled) {
      feedbackEl.textContent = "Facebook Image OCR is disabled. Enable the toggle above to inspect Facebook images.";
      feedbackEl.className = "feedback-line";
    } else if (feedbackEl.textContent.startsWith("Facebook Image OCR is disabled")) {
      feedbackEl.textContent = "";
    }
  }

  toggleEl.addEventListener("change", () => {
    localStorage.setItem(STORAGE_KEY, String(toggleEl.checked));
    updateToggleUI();
  });
  updateToggleUI();

  function getEligibleFacebookResults(sessionData) {
    const items = (sessionData && Array.isArray(sessionData.results) ? sessionData.results : []).filter(
      (r) => String(r.source_id || "").toLowerCase() === "facebook"
    );
    return items.map((r) => ({
      source_id: "facebook",
      source_name: r.source_name || "Facebook (Public Index)",
      post_url: r.url || null,
      image_url: extractImageHintFromResult(r),
    }));
  }

  function extractImageHintFromResult(r) {
    const url = String(r.url || "");
    if (/\.(png|jpe?g|webp|bmp|tiff?)(\?|$)/i.test(url) || url.includes("fbcdn.net")) {
      return url;
    }
    return null;
  }

  function setFeedback(msg, type = "") {
    feedbackEl.textContent = msg;
    feedbackEl.className = `feedback-line ${type}`.trim();
  }

  function renderOcrResults(data) {
    summaryRow.innerHTML = "";
    resultsList.innerHTML = "";

    const counts = [
      `Discovered: ${data.discovered_image_count ?? 0}`,
      `Processed: ${data.processed_image_count}`,
      `Matched: ${data.matched_image_count}`,
      `Time: ${data.duration_seconds}s`,
    ];
    for (const txt of counts) {
      const pill = document.createElement("span");
      pill.className = "badge badge-muted";
      pill.textContent = txt;
      summaryRow.appendChild(pill);
    }

    if (Array.isArray(data.processing_errors) && data.processing_errors.length > 0) {
      const errBox = document.createElement("div");
      errBox.className = "fb-ocr-errors";
      errBox.textContent = data.processing_errors.join(" | ");
      resultsList.appendChild(errBox);
    }

    if (!Array.isArray(data.results) || data.results.length === 0) {
      const empty = document.createElement("div");
      empty.className = "muted";
      empty.style.fontSize = "12px";
      empty.textContent =
        "No publicly accessible Facebook images or uploaded images produced OCR results.";
      resultsList.appendChild(empty);
      return;
    }

    for (const item of data.results) {
      const meta = OCR_STATUS_META[item.processing_status] || {
        label: item.processing_status || "UNKNOWN",
        cls: "badge-muted",
      };
      const card = document.createElement("article");
      card.className = "fb-ocr-card";

      const previewHtml = item.preview_data_url
        ? `<img class="fb-ocr-thumb" src="${escapeHtml(item.preview_data_url)}" alt="Facebook OCR image preview" />`
        : `<div class="fb-ocr-thumb fb-ocr-thumb-placeholder">No Preview</div>`;

      const termsHtml =
        item.matched_terms && item.matched_terms.length
          ? item.matched_terms
              .map((t) => `<span class="badge badge-accent">${escapeHtml(t)}</span>`)
              .join(" ")
          : `<span class="muted">None</span>`;

      const postLinkHtml = item.post_url
        ? `<a href="${escapeHtml(item.post_url)}" target="_blank" rel="noopener noreferrer" class="ai-evidence-link">${escapeHtml(item.post_url)}</a>`
        : `<span class="muted">${escapeHtml(item.image_url || "User-uploaded image")}</span>`;

      const rawText = item.extracted_text || "";
      const shortText = rawText.length > 220 ? `${rawText.slice(0, 220)}...` : rawText;

      card.innerHTML = `
        <div class="fb-ocr-card-grid">
          <div class="fb-ocr-preview-col">${previewHtml}</div>
          <div class="fb-ocr-main-col">
            <div class="fb-ocr-head">
              <span class="badge ${meta.cls}">${escapeHtml(meta.label)}</span>
              <span class="badge badge-muted">CONF: ${escapeHtml(String(item.ocr_confidence ?? 0))}%</span>
              <span class="badge badge-muted">SIM: ${escapeHtml(String(item.text_similarity_score ?? 0))}%</span>
              <span class="badge badge-muted">MATCH: ${escapeHtml(String(item.match_type || "none"))}</span>
            </div>
            <div class="fb-ocr-meta-line">
              <strong>Source:</strong> ${escapeHtml(item.source_name || "Facebook")} • ${postLinkHtml}
            </div>
            <div class="fb-ocr-terms">
              <strong>Matched Terms:</strong> ${termsHtml}
            </div>
            ${
              item.error_message
                ? `<p class="fb-ocr-err-note">${escapeHtml(item.error_message)}</p>`
                : ""
            }
            <div class="fb-ocr-text-box">
              <div class="fb-ocr-text-preview mono">${escapeHtml(shortText || "(No text extracted)")}</div>
              ${
                rawText.length > 220
                  ? `<details class="fb-ocr-expand">
                       <summary>Show full extracted text (${rawText.length} chars)</summary>
                       <pre class="fb-ocr-full-text mono">${escapeHtml(rawText)}</pre>
                     </details>`
                  : ""
              }
            </div>
          </div>
        </div>
      `;
      resultsList.appendChild(card);
    }
  }

  async function executeFacebookOcr(isAutoTriggered = false) {
    if (!toggleEl.checked) {
      updateToggleUI();
      return;
    }
    const query = (queryInput.value || state.lastSearchQuery || "").trim();
    if (query.length < 2) {
      if (!isAutoTriggered) {
        setFeedback("Enter a search query (at least 2 characters) to match OCR text against.", "error");
      }
      return;
    }

    const files = Array.from(fileInput.files || []);
    const imageRefs = getEligibleFacebookResults(state.sessionData);
    const manualImageUrl = (imageUrlInput.value || "").trim();
    const manualPostUrl = (postUrlInput.value || "").trim() || null;

    if (manualImageUrl) {
      imageRefs.unshift({
        source_id: "facebook",
        source_name: "Facebook (Public Image URL)",
        post_url: manualPostUrl,
        image_url: manualImageUrl,
      });
    }

    runBtn.disabled = true;
    runBtn.textContent = "AUTO-DISCOVERING & OCR...";
    setFeedback(
      "Auto-discovering public Facebook images & running local PaddleOCR + RapidFuzz matching...",
      "ok"
    );

    try {
      let res;
      if (files.length > 0) {
        const formData = new FormData();
        formData.append("search_query", query);
        formData.append("facebook_ocr_enabled", String(toggleEl.checked));
        formData.append("auto_discover", "false");
        if (imageRefs.length > 0) {
          formData.append("images_json", JSON.stringify(imageRefs));
        }
        for (const f of files) {
          formData.append("files", f);
        }
        res = await fetch("/api/facebook-ocr/search", {
          method: "POST",
          body: formData,
        });
      } else {
        res = await fetch("/api/facebook-ocr/search", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            search_query: query,
            images: imageRefs,
            facebook_ocr_enabled: toggleEl.checked,
            auto_discover: true,
          }),
        });
      }

      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        setFeedback(errBody.detail || "Facebook OCR request failed.", "error");
        return;
      }

      const data = await res.json();
      setFeedback(
        `Completed in ${data.duration_seconds}s • Discovered ${data.discovered_image_count ?? 0}, processed ${data.processed_image_count}, matched ${data.matched_image_count}.`,
        "ok"
      );
      renderOcrResults(data);
    } catch {
      setFeedback("Network or local backend error while running Facebook OCR.", "error");
    } finally {
      runBtn.disabled = !toggleEl.checked;
      runBtn.textContent = "RUN FACEBOOK OCR";
    }
  }

  runBtn.addEventListener("click", () => executeFacebookOcr(false));

  return {
    syncFromSession(sessionData) {
      panel.classList.remove("hidden");
      if (state.lastSearchQuery) {
        queryInput.value = state.lastSearchQuery;
      }
      summaryRow.innerHTML = "";
      resultsList.innerHTML = "";

      const presetEl = document.getElementById("presetSelect");
      const presetVal = presetEl ? presetEl.value : "social_forums";
      const hasFbHits = (sessionData && Array.isArray(sessionData.results) ? sessionData.results : []).some(
        (r) => String(r.source_id || "").toLowerCase() === "facebook"
      );
      const shouldAutoRun =
        toggleEl.checked &&
        Boolean(queryInput.value.trim().length >= 2) &&
        (hasFbHits || presetVal === "social_forums" || presetVal === "all");

      if (shouldAutoRun) {
        executeFacebookOcr(true);
      } else if (toggleEl.checked) {
        setFeedback(
          "Click RUN FACEBOOK OCR to auto-discover public Facebook images for this query or upload screenshots.",
          ""
        );
      } else {
        updateToggleUI();
      }
    },
  };
}
