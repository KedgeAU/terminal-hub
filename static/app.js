"use strict";

const FLEET_POLL_INTERVAL_MS = 15000;

const state = {
  fleet: null,
  drops: [],
  links: [],
  activeTag: "",
  searchQuery: "",
  editingDropId: null,
  deferredInstallPrompt: null,
  pollTimer: null,
};

const els = {
  syncDot: document.getElementById("sync-dot"),
  syncLabel: document.getElementById("sync-label"),
  installBtn: document.getElementById("install-btn"),
  refreshBtn: document.getElementById("refresh-btn"),
  offlineBanner: document.getElementById("offline-banner"),
  braveSearchForm: document.getElementById("brave-search-form"),
  braveSearchInput: document.getElementById("brave-search-input"),
  fleetGrid: document.getElementById("fleet-grid"),
  fleetUpdated: document.getElementById("fleet-updated"),
  dropsCount: document.getElementById("drops-count"),
  dropForm: document.getElementById("drop-form"),
  dropText: document.getElementById("drop-text"),
  dropTag: document.getElementById("drop-tag"),
  dropPinned: document.getElementById("drop-pinned"),
  dropSubmit: document.getElementById("drop-submit"),
  dropsSearch: document.getElementById("drops-search"),
  tagChips: document.getElementById("tag-chips"),
  dropsList: document.getElementById("drops-list"),
  toggleLinkForm: document.getElementById("toggle-link-form"),
  cancelLinkForm: document.getElementById("cancel-link-form"),
  linkForm: document.getElementById("link-form"),
  linkTitle: document.getElementById("link-title"),
  linkUrl: document.getElementById("link-url"),
  linkCategory: document.getElementById("link-category"),
  linkOrder: document.getElementById("link-order"),
  linksList: document.getElementById("links-list"),
  toastRegion: document.getElementById("toast-region"),
};

// ---------------------------------------------------------------------------
// Utilities
// ---------------------------------------------------------------------------

function createEl(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined && text !== null) el.textContent = String(text);
  return el;
}

function showToast(message, variant = "success") {
  const toast = createEl("div", `toast ${variant}`, message);
  els.toastRegion.appendChild(toast);
  window.setTimeout(() => {
    toast.remove();
  }, 2600);
}

function formatTime(isoString) {
  if (!isoString) return "—";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return isoString;
  return date.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

function formatDropDate(isoString) {
  if (!isoString) return "";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return isoString;
  return date.toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function extractHostname(urlString) {
  try {
    return new URL(urlString).host;
  } catch {
    return urlString;
  }
}

function resolveDirectUrl(rawInput) {
  const value = String(rawInput || "").trim();
  if (!value || /\s/.test(value)) {
    return null;
  }

  // Explicit http(s) URL
  if (/^https?:\/\//i.test(value)) {
    try {
      const parsed = new URL(value);
      if ((parsed.protocol === "http:" || parsed.protocol === "https:") && parsed.hostname) {
        return parsed.href;
      }
    } catch {
      return null;
    }
    return null;
  }

  // Bare localhost[:port][/path]
  if (/^localhost(?::\d{1,5})?(?:[/?#].*)?$/i.test(value)) {
    try {
      return new URL(`http://${value}`).href;
    } catch {
      return null;
    }
  }

  // Bare IPv4[:port][/path]
  const ipv4Match = value.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?::\d{1,5})?(?:[/?#].*)?$/);
  if (ipv4Match) {
    const octets = ipv4Match.slice(1, 5).map(Number);
    if (octets.every((n) => n >= 0 && n <= 255)) {
      try {
        return new URL(`http://${value}`).href;
      } catch {
        return null;
      }
    }
    return null;
  }

  // Bare domain[:port][/path] (e.g., github.com, mac-mini.tailnet.ts.net:8443)
  if (/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(?::\d{1,5})?(?:[/?#].*)?$/i.test(value)) {
    try {
      return new URL(`https://${value}`).href;
    } catch {
      return null;
    }
  }

  return null;
}

function isTypingElement(el) {
  if (!el || !(el instanceof HTMLElement)) return false;
  const tag = el.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
    return true;
  }
  return Boolean(el.isContentEditable);
}

function thresholdClass(percent) {
  if (percent === null || percent === undefined) return "";
  if (percent >= 90) return "error";
  if (percent >= 75) return "warn";
  return "";
}

function tempThresholdClass(tempC) {
  if (tempC === null || tempC === undefined || Number.isNaN(Number(tempC))) {
    return "temp-empty";
  }
  const value = Number(tempC);
  if (value > 80) return "temp-hot";
  if (value >= 60) return "temp-warm";
  return "temp-cool";
}

function formatTempC(tempC) {
  return `${Number(tempC).toFixed(1)}°C`;
}

async function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to execCommand fallback (e.g., plain HTTP LAN access)
    }
  }
  const helper = document.createElement("textarea");
  helper.value = text;
  helper.setAttribute("readonly", "");
  helper.style.position = "fixed";
  helper.style.opacity = "0";
  document.body.appendChild(helper);
  helper.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  helper.remove();
  return ok;
}

async function apiFetch(path, options = {}) {
  const response = await fetch(path, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });

  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const body = await response.json();
      if (body && typeof body.detail === "string") {
        detail = body.detail;
      } else if (body && Array.isArray(body.detail) && body.detail[0]?.msg) {
        detail = body.detail[0].msg;
      }
    } catch {
      // Keep default message
    }
    throw new Error(detail);
  }
  return response.json();
}

function updateSyncStatus(status, text) {
  els.syncDot.className = `status-dot ${status}`;
  els.syncLabel.textContent = text;
}

// ---------------------------------------------------------------------------
// Fleet Rendering & Polling
// ---------------------------------------------------------------------------

function buildMeter(label, valueText, percent) {
  const row = createEl("div", "metric-row");
  const header = createEl("div", "metric-header");
  header.appendChild(createEl("span", "metric-label", label));
  header.appendChild(createEl("span", "metric-value mono", valueText));

  const track = createEl("div", "meter-track");
  const clamped = Math.max(0, Math.min(100, Number(percent) || 0));
  const fill = createEl("div", `meter-fill ${thresholdClass(percent)}`.trim());
  fill.style.width = `${clamped}%`;
  track.appendChild(fill);

  row.appendChild(header);
  row.appendChild(track);
  return row;
}

function buildTempRow(cpuTempC, gpuTempC) {
  const row = createEl("div", "metric-row metric-row-temp");
  const header = createEl("div", "metric-header");
  header.appendChild(createEl("span", "metric-label", "TEMP"));

  const hasCpu = cpuTempC !== null && cpuTempC !== undefined && !Number.isNaN(Number(cpuTempC));
  const hasGpu = gpuTempC !== null && gpuTempC !== undefined && !Number.isNaN(Number(gpuTempC));

  const valueWrap = createEl("span", "metric-value mono temp-readout");

  if (!hasCpu && !hasGpu) {
    valueWrap.appendChild(createEl("span", "temp-empty", "—"));
  } else if (hasCpu && !hasGpu) {
    valueWrap.appendChild(createEl("span", tempThresholdClass(cpuTempC), formatTempC(cpuTempC)));
  } else if (!hasCpu && hasGpu) {
    const gpuWrap = createEl("span");
    gpuWrap.appendChild(createEl("span", "temp-sublabel", "GPU"));
    gpuWrap.appendChild(createEl("span", tempThresholdClass(gpuTempC), formatTempC(gpuTempC)));
    valueWrap.appendChild(gpuWrap);
  } else {
    valueWrap.appendChild(createEl("span", tempThresholdClass(cpuTempC), formatTempC(cpuTempC)));
    valueWrap.appendChild(createEl("span", "temp-sep", "·"));
    const gpuWrap = createEl("span");
    gpuWrap.appendChild(createEl("span", "temp-sublabel", "GPU"));
    gpuWrap.appendChild(createEl("span", tempThresholdClass(gpuTempC), formatTempC(gpuTempC)));
    valueWrap.appendChild(gpuWrap);
  }

  header.appendChild(valueWrap);
  row.appendChild(header);
  return row;
}

function renderFleet(data) {
  els.fleetGrid.replaceChildren();
  els.fleetUpdated.textContent = data?.checked_at
    ? `Updated ${formatTime(data.checked_at)}`
    : "—";

  const hosts = Array.isArray(data?.hosts) ? data.hosts : [];
  if (hosts.length === 0) {
    els.fleetGrid.appendChild(createEl("div", "empty-state fleet-card", "No fleet hosts configured."));
    return;
  }

  let onlineCount = 0;

  for (const host of hosts) {
    if (host.online) onlineCount += 1;

    const card = createEl("article", "card fleet-card");

    const top = createEl("div", "fleet-card-top");
    const identity = createEl("div", "fleet-identity");
    const nameRow = createEl("div", "fleet-name-row");
    nameRow.appendChild(createEl("h3", "fleet-name", host.label || host.id));

    const platformText = host.platform === "macos" ? "macOS" : "Windows";
    nameRow.appendChild(createEl("span", `platform-badge ${host.platform} mono`, platformText));
    identity.appendChild(nameRow);

    identity.appendChild(
      createEl(
        "span",
        "fleet-hostname mono",
        host.hostname ? host.hostname : "host unavailable"
      )
    );

    const statePill = createEl(
      "div",
      `fleet-state mono ${host.online ? "online" : "offline"}`
    );
    statePill.appendChild(
      createEl("span", `status-dot ${host.online ? "online" : "error"}`)
    );
    const latencyLabel =
      host.online && host.latency_ms !== null
        ? `Online · ${host.latency_ms}ms`
        : host.online
        ? "Online"
        : "Offline";
    statePill.appendChild(createEl("span", "", latencyLabel));

    top.appendChild(identity);
    top.appendChild(statePill);
    card.appendChild(top);

    if (host.online) {
      const metaGrid = createEl("div", "fleet-meta-grid");

      const osItem = createEl("div", "meta-item");
      osItem.appendChild(createEl("span", "meta-label", "OS"));
      osItem.appendChild(createEl("span", "meta-value mono", host.os || "—"));

      const uptimeItem = createEl("div", "meta-item");
      uptimeItem.appendChild(createEl("span", "meta-label", "Uptime"));
      uptimeItem.appendChild(createEl("span", "meta-value mono", host.uptime || "—"));

      metaGrid.appendChild(osItem);
      metaGrid.appendChild(uptimeItem);
      card.appendChild(metaGrid);

      const metrics = createEl("div", "metrics-stack");
      const cpuVal =
        host.cpu_percent !== null && host.cpu_percent !== undefined
          ? `${host.cpu_percent.toFixed(1)}%`
          : "—";
      metrics.appendChild(buildMeter("CPU", cpuVal, host.cpu_percent));

      let ramVal = "—";
      if (host.ram_used_gb !== null && host.ram_total_gb !== null) {
        const pctStr =
          host.ram_percent !== null && host.ram_percent !== undefined
            ? ` (${host.ram_percent.toFixed(0)}%)`
            : "";
        ramVal = `${host.ram_used_gb.toFixed(1)} / ${host.ram_total_gb.toFixed(1)} GB${pctStr}`;
      } else if (host.ram_percent !== null && host.ram_percent !== undefined) {
        ramVal = `${host.ram_percent.toFixed(1)}%`;
      }
      metrics.appendChild(buildMeter("Memory", ramVal, host.ram_percent));
      metrics.appendChild(buildTempRow(host.cpuTempC, host.gpuTempC));

      card.appendChild(metrics);
    } else {
      const noteText = host.error
        ? `Status: ${host.error}. Check agent service or Tailscale reachability.`
        : "Host offline or unreachable.";
      card.appendChild(createEl("div", "fleet-offline-note mono", noteText));
    }

    els.fleetGrid.appendChild(card);
  }

  if (onlineCount === hosts.length) {
    updateSyncStatus("online", `${onlineCount}/${hosts.length} online`);
  } else if (onlineCount > 0) {
    updateSyncStatus("warn", `${onlineCount}/${hosts.length} online`);
  } else {
    updateSyncStatus("error", `0/${hosts.length} online`);
  }
}

async function loadFleet() {
  try {
    const data = await apiFetch("/api/fleet");
    state.fleet = data;
    renderFleet(data);
    els.offlineBanner.hidden = true;
  } catch (error) {
    updateSyncStatus("error", "Disconnected");
    els.offlineBanner.hidden = false;
    if (!state.fleet) {
      els.fleetGrid.replaceChildren(
        createEl("div", "empty-state fleet-card", error.message)
      );
    }
  }
}

// ---------------------------------------------------------------------------
// Command Drops CRUD & Rendering
// ---------------------------------------------------------------------------

function getFilteredDrops() {
  const query = state.searchQuery.trim().toLowerCase();
  return state.drops.filter((drop) => {
    if (state.activeTag && drop.tag !== state.activeTag) {
      return false;
    }
    if (!query) return true;
    return (
      drop.text.toLowerCase().includes(query) ||
      (drop.tag && drop.tag.toLowerCase().includes(query))
    );
  });
}

function renderTagChips() {
  const tags = Array.from(
    new Set(state.drops.map((d) => d.tag).filter(Boolean))
  ).sort();

  els.tagChips.replaceChildren();
  if (tags.length === 0) return;

  const allChip = createEl(
    "button",
    `chip ${state.activeTag === "" ? "active" : ""}`.trim(),
    "all"
  );
  allChip.type = "button";
  allChip.addEventListener("click", () => {
    state.activeTag = "";
    renderTagChips();
    renderDrops();
  });
  els.tagChips.appendChild(allChip);

  for (const tag of tags) {
    const chip = createEl(
      "button",
      `chip ${state.activeTag === tag ? "active" : ""}`.trim(),
      `#${tag}`
    );
    chip.type = "button";
    chip.addEventListener("click", () => {
      state.activeTag = state.activeTag === tag ? "" : tag;
      renderTagChips();
      renderDrops();
    });
    els.tagChips.appendChild(chip);
  }
}

function renderDrops() {
  const filtered = getFilteredDrops();
  const total = state.drops.length;
  els.dropsCount.textContent =
    filtered.length === total
      ? `${total} ${total === 1 ? "item" : "items"}`
      : `${filtered.length} of ${total}`;

  els.dropsList.replaceChildren();

  if (filtered.length === 0) {
    const emptyMsg =
      total === 0
        ? "No command drops yet. Paste a snippet above to share it across Pixel, Surface, and Mac."
        : "No drops match the current filter.";
    els.dropsList.appendChild(createEl("div", "empty-state", emptyMsg));
    return;
  }

  for (const drop of filtered) {
    const card = createEl("article", `card drop-card ${drop.pinned ? "pinned" : ""}`.trim());

    if (state.editingDropId === drop.id) {
      const form = createEl("form", "drop-edit-form");

      const textarea = createEl("textarea", "input textarea mono");
      textarea.value = drop.text;
      textarea.rows = 3;
      textarea.required = true;
      textarea.setAttribute("aria-label", "Edit drop text");

      const controls = createEl("div", "drop-edit-controls");
      const tagInput = createEl("input", "input input-tag mono");
      tagInput.type = "text";
      tagInput.value = drop.tag || "";
      tagInput.placeholder = "tag";
      tagInput.maxLength = 48;
      tagInput.setAttribute("aria-label", "Edit drop tag");

      const buttons = createEl("div", "drop-edit-buttons");
      const cancelBtn = createEl("button", "btn btn-secondary btn-compact", "Cancel");
      cancelBtn.type = "button";
      cancelBtn.addEventListener("click", () => {
        state.editingDropId = null;
        renderDrops();
      });

      const saveBtn = createEl("button", "btn btn-primary btn-compact", "Save");
      saveBtn.type = "submit";

      buttons.appendChild(cancelBtn);
      buttons.appendChild(saveBtn);
      controls.appendChild(tagInput);
      controls.appendChild(buttons);

      form.appendChild(textarea);
      form.appendChild(controls);

      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const nextText = textarea.value.trim();
        if (!nextText) return;
        saveBtn.disabled = true;
        try {
          const updated = await apiFetch(`/api/drops/${drop.id}`, {
            method: "PATCH",
            body: JSON.stringify({
              text: nextText,
              tag: tagInput.value.trim(),
            }),
          });
          state.drops = state.drops.map((d) => (d.id === drop.id ? updated : d));
          state.editingDropId = null;
          renderTagChips();
          renderDrops();
          showToast("Drop updated");
        } catch (err) {
          showToast(err.message, "error");
          saveBtn.disabled = false;
        }
      });

      card.appendChild(form);
      els.dropsList.appendChild(card);
      continue;
    }

    const header = createEl("div", "drop-header");
    const badges = createEl("div", "drop-badges");

    if (drop.pinned) {
      badges.appendChild(createEl("span", "pin-pill mono", "Pinned"));
    }
    if (drop.tag) {
      badges.appendChild(createEl("span", "tag-pill mono", `#${drop.tag}`));
    }

    header.appendChild(badges);
    header.appendChild(createEl("time", "drop-time mono", formatDropDate(drop.created_at)));
    card.appendChild(header);

    const pre = createEl("pre", "drop-body mono");
    const code = createEl("code", "", drop.text);
    pre.appendChild(code);
    card.appendChild(pre);

    const actions = createEl("div", "drop-actions");

    const copyBtn = createEl("button", "btn btn-secondary btn-compact", "Copy");
    copyBtn.type = "button";
    copyBtn.addEventListener("click", async () => {
      const ok = await copyText(drop.text);
      if (ok) {
        copyBtn.textContent = "Copied";
        showToast("Copied to clipboard");
        window.setTimeout(() => {
          copyBtn.textContent = "Copy";
        }, 1200);
      } else {
        showToast("Clipboard copy failed", "error");
      }
    });

    const pinBtn = createEl(
      "button",
      `btn btn-ghost btn-compact ${drop.pinned ? "active" : ""}`.trim(),
      drop.pinned ? "Unpin" : "Pin"
    );
    pinBtn.type = "button";
    pinBtn.addEventListener("click", async () => {
      pinBtn.disabled = true;
      try {
        await apiFetch(`/api/drops/${drop.id}`, {
          method: "PATCH",
          body: JSON.stringify({ pinned: !drop.pinned }),
        });
        await loadDrops();
        showToast(drop.pinned ? "Unpinned" : "Pinned to top");
      } catch (err) {
        showToast(err.message, "error");
        pinBtn.disabled = false;
      }
    });

    const editBtn = createEl("button", "btn btn-ghost btn-compact", "Edit");
    editBtn.type = "button";
    editBtn.addEventListener("click", () => {
      state.editingDropId = drop.id;
      renderDrops();
    });

    const deleteBtn = createEl("button", "btn btn-ghost btn-danger btn-compact", "Delete");
    deleteBtn.type = "button";
    deleteBtn.addEventListener("click", async () => {
      deleteBtn.disabled = true;
      try {
        await apiFetch(`/api/drops/${drop.id}`, { method: "DELETE" });
        state.drops = state.drops.filter((d) => d.id !== drop.id);
        if (state.activeTag && !state.drops.some((d) => d.tag === state.activeTag)) {
          state.activeTag = "";
        }
        renderTagChips();
        renderDrops();
        showToast("Drop deleted");
      } catch (err) {
        showToast(err.message, "error");
        deleteBtn.disabled = false;
      }
    });

    actions.appendChild(copyBtn);
    actions.appendChild(pinBtn);
    actions.appendChild(editBtn);
    actions.appendChild(deleteBtn);
    card.appendChild(actions);

    els.dropsList.appendChild(card);
  }
}

async function loadDrops() {
  try {
    state.drops = await apiFetch("/api/drops");
    renderTagChips();
    renderDrops();
  } catch (error) {
    if (state.drops.length === 0) {
      els.dropsList.replaceChildren(createEl("div", "empty-state", error.message));
    }
  }
}

// ---------------------------------------------------------------------------
// Quick Launch Bookmarks CRUD & Rendering
// ---------------------------------------------------------------------------

function renderLinks() {
  els.linksList.replaceChildren();

  if (state.links.length === 0) {
    els.linksList.appendChild(
      createEl("div", "empty-state", "No bookmarks yet. Click + Add Link to add a quick-launch tile.")
    );
    return;
  }

  for (const link of state.links) {
    const tile = createEl("div", "link-tile");

    const anchor = createEl("a", "link-tile-anchor");
    anchor.href = link.url;
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    anchor.appendChild(createEl("span", "link-title", link.title));
    anchor.appendChild(createEl("span", "link-host mono", extractHostname(link.url)));

    const delBtn = createEl("button", "link-tile-delete", "×");
    delBtn.type = "button";
    delBtn.setAttribute("aria-label", `Delete ${link.title}`);
    delBtn.title = `Remove ${link.title}`;
    delBtn.addEventListener("click", async () => {
      delBtn.disabled = true;
      try {
        await apiFetch(`/api/links/${link.id}`, { method: "DELETE" });
        state.links = state.links.filter((item) => item.id !== link.id);
        renderLinks();
        showToast(`Removed ${link.title}`);
      } catch (err) {
        showToast(err.message, "error");
        delBtn.disabled = false;
      }
    });

    tile.appendChild(anchor);
    tile.appendChild(delBtn);
    els.linksList.appendChild(tile);
  }
}

async function loadLinks() {
  try {
    state.links = await apiFetch("/api/links");
    renderLinks();
  } catch (error) {
    if (state.links.length === 0) {
      els.linksList.replaceChildren(createEl("div", "empty-state", error.message));
    }
  }
}

// ---------------------------------------------------------------------------
// Events, Polling & PWA Setup
// ---------------------------------------------------------------------------

if (els.braveSearchForm && els.braveSearchInput) {
  els.braveSearchForm.addEventListener("submit", (event) => {
    const trimmed = els.braveSearchInput.value.trim();
    if (!trimmed) {
      event.preventDefault();
      els.braveSearchInput.focus();
      return;
    }

    const directUrl = resolveDirectUrl(trimmed);
    if (directUrl) {
      event.preventDefault();
      window.location.assign(directUrl);
      return;
    }

    els.braveSearchInput.value = trimmed;
  });
}

document.addEventListener("keydown", (event) => {
  if (!els.braveSearchInput) return;

  if (
    event.key === "/" &&
    !event.ctrlKey &&
    !event.metaKey &&
    !event.altKey &&
    !isTypingElement(event.target) &&
    !isTypingElement(document.activeElement)
  ) {
    event.preventDefault();
    els.braveSearchInput.focus();
    els.braveSearchInput.select();
    return;
  }

  if (event.key === "Escape" && document.activeElement === els.braveSearchInput) {
    els.braveSearchInput.blur();
  }
});

function setLinkFormOpen(isOpen) {
  els.linkForm.hidden = !isOpen;
  els.toggleLinkForm.setAttribute("aria-expanded", String(isOpen));
  els.toggleLinkForm.textContent = isOpen ? "Close" : "+ Add Link";
  if (isOpen) {
    els.linkTitle.focus();
  }
}

els.toggleLinkForm.addEventListener("click", () => {
  setLinkFormOpen(els.linkForm.hidden);
});

els.cancelLinkForm.addEventListener("click", () => {
  els.linkForm.reset();
  setLinkFormOpen(false);
});

els.dropForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = els.dropText.value.trim();
  if (!text) return;

  els.dropSubmit.disabled = true;
  try {
    await apiFetch("/api/drops", {
      method: "POST",
      body: JSON.stringify({
        text,
        tag: els.dropTag.value.trim(),
        pinned: els.dropPinned.checked,
      }),
    });
    els.dropForm.reset();
    await loadDrops();
    showToast("Drop saved");
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    els.dropSubmit.disabled = false;
  }
});

els.dropText.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
    event.preventDefault();
    els.dropForm.requestSubmit();
  }
});

els.dropsSearch.addEventListener("input", () => {
  state.searchQuery = els.dropsSearch.value;
  renderDrops();
});

els.linkForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const title = els.linkTitle.value.trim();
  const url = els.linkUrl.value.trim();
  const category = els.linkCategory.value.trim() || "General";
  const orderRaw = els.linkOrder.value.trim();
  const sortOrder = orderRaw === "" ? null : Number.parseInt(orderRaw, 10);

  if (!title || !url) return;

  try {
    await apiFetch("/api/links", {
      method: "POST",
      body: JSON.stringify({
        title,
        url,
        category,
        sort_order: Number.isNaN(sortOrder) ? null : sortOrder,
      }),
    });
    els.linkForm.reset();
    setLinkFormOpen(false);
    await loadLinks();
    showToast(`Added ${title}`);
  } catch (err) {
    showToast(err.message, "error");
  }
});

async function refreshAll() {
  els.refreshBtn.classList.add("btn-spin");
  els.refreshBtn.disabled = true;
  try {
    await Promise.all([loadFleet(), loadDrops(), loadLinks()]);
  } finally {
    els.refreshBtn.classList.remove("btn-spin");
    els.refreshBtn.disabled = false;
  }
}

els.refreshBtn.addEventListener("click", () => {
  refreshAll();
});

function startPolling() {
  stopPolling();
  state.pollTimer = window.setInterval(() => {
    if (!document.hidden) {
      loadFleet();
    }
  }, FLEET_POLL_INTERVAL_MS);
}

function stopPolling() {
  if (state.pollTimer !== null) {
    window.clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    loadFleet();
    startPolling();
  } else {
    stopPolling();
  }
});

window.addEventListener("online", () => {
  els.offlineBanner.hidden = true;
  refreshAll();
});

window.addEventListener("offline", () => {
  els.offlineBanner.hidden = false;
  updateSyncStatus("warn", "Offline");
});

window.addEventListener("beforeinstallprompt", (event) => {
  event.preventDefault();
  state.deferredInstallPrompt = event;
  els.installBtn.hidden = false;
});

els.installBtn.addEventListener("click", async () => {
  if (!state.deferredInstallPrompt) return;
  state.deferredInstallPrompt.prompt();
  await state.deferredInstallPrompt.userChoice;
  state.deferredInstallPrompt = null;
  els.installBtn.hidden = true;
});

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {
      // Service worker registration may fail on non-HTTPS non-localhost origins.
    });
  });
}

// Initial bootstrap
refreshAll();
startPolling();
