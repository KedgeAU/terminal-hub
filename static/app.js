"use strict";

const FLEET_POLL_INTERVAL_MS = 15000;
const XBOX_POLL_INTERVAL_MS = 120000;
const THEME_STORAGE_KEY = "terminal-hub-theme";
const THEME_META_COLORS = {
  "tokyo-storm": "#1a1b26",
  basalt: "#11161D",
};

const state = {
  fleet: null,
  xbox: null,
  xboxLoaded: false,
  xboxDrawerOpen: false,
  xboxActiveTitleId: null,
  xboxActiveTab: "in_progress",
  xboxAchievements: {},
  xboxLoadingTitleId: null,
  revealedSecrets: new Set(),
  drops: [],
  links: [],
  activeTag: "",
  searchQuery: "",
  editingDropId: null,
  reorderingLinks: false,
  draggedLinkId: null,
  reorderRequestSeq: 0,
  deferredInstallPrompt: null,
  pollTimer: null,
  xboxPollTimer: null,
};

const els = {
  themeOptions: Array.from(document.querySelectorAll(".theme-option")),
  themeColorMeta: document.querySelector('meta[name="theme-color"]'),
  syncDot: document.getElementById("sync-dot"),
  syncLabel: document.getElementById("sync-label"),
  installBtn: document.getElementById("install-btn"),
  refreshBtn: document.getElementById("refresh-btn"),
  offlineBanner: document.getElementById("offline-banner"),
  braveSearchForm: document.getElementById("brave-search-form"),
  braveSearchInput: document.getElementById("brave-search-input"),
  fleetGrid: document.getElementById("fleet-grid"),
  fleetUpdated: document.getElementById("fleet-updated"),
  xboxSlot: document.getElementById("xbox-slot"),
  xboxUpdated: document.getElementById("xbox-updated"),
  dropsCount: document.getElementById("drops-count"),
  dropsToolbar: document.getElementById("drops-toolbar"),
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
  linksToolbar: document.getElementById("links-toolbar"),
  linksReorderHint: document.getElementById("links-reorder-hint"),
  toggleReorderLinks: document.getElementById("toggle-reorder-links"),
  linksList: document.getElementById("links-list"),
  toastRegion: document.getElementById("toast-region"),
  xboxDrawerBackdrop: document.getElementById("xbox-drawer-backdrop"),
  xboxDrawer: document.getElementById("xbox-drawer"),
  xboxDrawerTitle: document.getElementById("xbox-drawer-title"),
  xboxDrawerSubtitle: document.getElementById("xbox-drawer-subtitle"),
  xboxDrawerRefresh: document.getElementById("xbox-drawer-refresh"),
  xboxDrawerClose: document.getElementById("xbox-drawer-close"),
  xboxGamesRow: document.getElementById("xbox-games-row"),
  xboxDrawerBody: document.getElementById("xbox-drawer-body"),
  xboxCountInProgress: document.getElementById("xbox-count-in-progress"),
  xboxCountLocked: document.getElementById("xbox-count-locked"),
  xboxCountUnlocked: document.getElementById("xbox-count-unlocked"),
  xboxTabs: Array.from(document.querySelectorAll(".xbox-tab")),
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

function buildMeter(label, valueText, percent, colorClassOverride = null) {
  const row = createEl("div", "metric-row");
  const header = createEl("div", "metric-header");
  header.appendChild(createEl("span", "metric-label", label));
  header.appendChild(createEl("span", "metric-value mono", valueText));

  const track = createEl("div", "meter-track");
  const clamped = Math.max(0, Math.min(100, Number(percent) || 0));
  const fillClass =
    colorClassOverride !== null ? colorClassOverride : thresholdClass(percent);
  const fill = createEl("div", `meter-fill ${fillClass}`.trim());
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

function batteryThresholdClass(percent) {
  if (percent === null || percent === undefined) return "";
  if (percent <= 15) return "error";
  if (percent <= 30) return "warn";
  return "";
}

function formatGamerscore(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) {
    return "—";
  }
  return `${Number(value).toLocaleString()} G`;
}

function buildPixelCard(host) {
  const card = createEl("article", "card fleet-card");
  card.dataset.device = "pixel";

  const top = createEl("div", "fleet-card-top");
  const identity = createEl("div", "fleet-identity");
  const nameRow = createEl("div", "fleet-name-row");
  nameRow.appendChild(createEl("span", "device-dot device-dot-pixel"));
  nameRow.appendChild(createEl("h3", "fleet-name", host.label || "Pixel 10 Pro"));
  nameRow.appendChild(createEl("span", "platform-badge android mono", "Android"));
  identity.appendChild(nameRow);

  identity.appendChild(
    createEl(
      "span",
      "fleet-hostname mono",
      host.hostname ? host.hostname : "pixel"
    )
  );

  const freshness = host.freshness || "standby";
  let pillClass = "offline";
  let dotClass = "error";
  let pillLabel = "Offline";

  if (freshness === "fresh" || host.online) {
    pillClass = "online";
    dotClass = "online";
    pillLabel = "Online";
  } else if (freshness === "stale") {
    pillClass = "stale";
    dotClass = "warn";
    pillLabel = host.freshness_label || "Stale";
  } else if (host.tailscale_reachable) {
    pillClass = "reachable";
    dotClass = "cyan";
    pillLabel = "Standby";
  }

  const statePill = createEl("div", `fleet-state mono ${pillClass}`);
  statePill.appendChild(createEl("span", `status-dot ${dotClass}`));
  statePill.appendChild(createEl("span", "", pillLabel));

  top.appendChild(identity);
  top.appendChild(statePill);
  card.appendChild(top);

  const hasTelemetry = freshness === "fresh" || freshness === "stale";

  const metaGrid = createEl("div", "fleet-meta-grid");
  const osItem = createEl("div", "meta-item");
  osItem.appendChild(createEl("span", "meta-label", "OS"));
  osItem.appendChild(createEl("span", "meta-value mono", host.os || "Android"));

  const secondItem = createEl("div", "meta-item");
  if (hasTelemetry && host.uptime) {
    secondItem.appendChild(createEl("span", "meta-label", "Uptime"));
    secondItem.appendChild(createEl("span", "meta-value mono", host.uptime));
  } else {
    secondItem.appendChild(createEl("span", "meta-label", "Tailscale"));
    secondItem.appendChild(
      createEl("span", "meta-value mono", host.tailscale_status || "Unknown")
    );
  }
  metaGrid.appendChild(osItem);
  metaGrid.appendChild(secondItem);
  card.appendChild(metaGrid);

  const hasBattery =
    host.battery_percent !== null &&
    host.battery_percent !== undefined &&
    !Number.isNaN(Number(host.battery_percent));

  if (hasTelemetry || hasBattery) {
    const metrics = createEl("div", "metrics-stack");

    const batSuffix =
      host.battery_charging === true
        ? " · ⚡ Charging"
        : host.battery_status
        ? ` · ${host.battery_status}`
        : "";
    const batLabel = hasBattery
      ? `${Math.round(Number(host.battery_percent))}%${batSuffix}`
      : "—";
    metrics.appendChild(
      buildMeter(
        "Battery",
        batLabel,
        hasBattery ? host.battery_percent : 0,
        hasBattery ? batteryThresholdClass(host.battery_percent) : ""
      )
    );

    if (host.ram_used_gb !== null && host.ram_total_gb !== null) {
      const pctStr =
        host.ram_percent !== null && host.ram_percent !== undefined
          ? ` (${host.ram_percent.toFixed(0)}%)`
          : "";
      const ramVal = `${host.ram_used_gb.toFixed(1)} / ${host.ram_total_gb.toFixed(1)} GB${pctStr}`;
      metrics.appendChild(buildMeter("Memory", ramVal, host.ram_percent));
    }

    const tempToDisplay =
      host.battery_temp_c !== null && host.battery_temp_c !== undefined
        ? host.battery_temp_c
        : host.cpuTempC;
    metrics.appendChild(buildTempRow(tempToDisplay, null));

    card.appendChild(metrics);

    const footerParts = [];
    if (host.freshness_label) footerParts.push(host.freshness_label);
    if (host.tailscale_status && host.tailscale_status !== "Unknown") {
      footerParts.push(`Tailscale ${host.tailscale_status}`);
    }
    if (footerParts.length > 0) {
      card.appendChild(createEl("div", "fleet-offline-note mono", footerParts.join(" · ")));
    }
  } else {
    const standby = createEl("div", "pixel-standby-summary");
    const row = createEl("div", "pixel-standby-row");
    row.appendChild(createEl("span", "metric-label", "Battery"));
    row.appendChild(createEl("span", "metric-value mono", "Awaiting push"));
    standby.appendChild(row);

    const noteText = host.tailscale_reachable
      ? "Reachable on Tailscale · Enable Terminal Hub push in RigPulse Android."
      : host.tailscale_last_seen
      ? `Last seen ${formatDropDate(host.tailscale_last_seen)}.`
      : "Awaiting first telemetry push from RigPulse Android.";
    standby.appendChild(createEl("div", "pixel-standby-note mono", noteText));
    card.appendChild(standby);
  }

  return card;
}

function buildXboxCard() {
  const card = createEl("article", "card fleet-card xbox-card-horizontal");
  card.dataset.device = "xbox";

  const xbox = state.xbox;

  const head = createEl("div", "xbox-card-head");
  const identity = createEl("div", "fleet-identity");
  const nameRow = createEl("div", "fleet-name-row");
  nameRow.appendChild(createEl("span", "device-dot device-dot-xbox"));
  nameRow.appendChild(createEl("h3", "fleet-name", "Xbox Series X"));
  nameRow.appendChild(createEl("span", "platform-badge xbox mono", "Xbox"));
  if (xbox?.gamertag) {
    nameRow.appendChild(createEl("span", "fleet-hostname mono", xbox.gamertag));
  }
  identity.appendChild(nameRow);

  let pillClass = "offline";
  let dotClass = "cyan";
  let pillText = "Loading…";

  if (state.xboxLoaded && xbox) {
    if (!xbox.configured) {
      pillClass = "stale";
      dotClass = "warn";
      pillText = "Key Needed";
    } else if (xbox.online) {
      pillClass = "online";
      dotClass = "online";
      pillText = "Online";
    } else if (xbox.stale) {
      pillClass = "stale";
      dotClass = "warn";
      pillText = "Cached";
    } else if (xbox.error && !xbox.current_game) {
      pillClass = "offline";
      dotClass = "error";
      pillText = "Unavailable";
    } else {
      pillClass = "reachable";
      dotClass = "cyan";
      pillText = xbox.presence_state || "Offline";
    }
  }

  const statePill = createEl("div", `fleet-state mono ${pillClass}`);
  statePill.appendChild(createEl("span", `status-dot ${dotClass}`));
  statePill.appendChild(createEl("span", "", pillText));

  head.appendChild(identity);
  head.appendChild(statePill);
  card.appendChild(head);

  if (!state.xboxLoaded) {
    card.appendChild(createEl("div", "fleet-offline-note mono", "Fetching OpenXBL presence & recent titles…"));
    return card;
  }

  if (!xbox || !xbox.configured) {
    card.appendChild(
      createEl(
        "div",
        "fleet-offline-note mono",
        xbox?.error || "Configure OPENXBL_API_KEY in .env to enable Xbox tracking."
      )
    );
    return card;
  }

  const game = xbox.current_game;
  if (game) {
    const body = createEl("div", "xbox-card-body");

    const strip = createEl("div", "xbox-game-strip");
    if (game.cover_url) {
      const img = createEl("img", "xbox-cover-thumb");
      img.src = game.cover_url;
      img.alt = "";
      img.loading = "lazy";
      strip.appendChild(img);
    } else {
      strip.appendChild(createEl("div", "xbox-cover-placeholder mono", "X"));
    }

    const meta = createEl("div", "xbox-game-meta");
    meta.appendChild(
      createEl("span", "xbox-game-kicker mono", game.is_playing_now ? "Playing Now" : "Last Played")
    );
    meta.appendChild(createEl("span", "xbox-game-title", game.name));
    const subParts = [];
    if (game.total_gamerscore > 0) {
      subParts.push(`${game.current_gamerscore.toLocaleString()} / ${game.total_gamerscore.toLocaleString()} G`);
    }
    if (game.current_achievements > 0) {
      subParts.push(`${game.current_achievements} unlocked`);
    }
    meta.appendChild(createEl("span", "xbox-game-sub mono", subParts.join(" · ") || "Xbox Live Title"));
    strip.appendChild(meta);
    body.appendChild(strip);

    const telemetryRow = createEl("div", "xbox-telemetry-row");

    const statsPair = createEl("div", "xbox-stats-pair");
    const gsItem = createEl("div", "meta-item");
    gsItem.appendChild(createEl("span", "meta-label", "Gamerscore"));
    gsItem.appendChild(createEl("span", "meta-value mono", formatGamerscore(xbox.gamerscore)));

    const timeItem = createEl("div", "meta-item");
    timeItem.appendChild(createEl("span", "meta-label", "Playtime"));
    timeItem.appendChild(createEl("span", "meta-value mono", game.playtime_display || "—"));

    statsPair.appendChild(gsItem);
    statsPair.appendChild(timeItem);
    telemetryRow.appendChild(statsPair);

    const completionWrap = createEl("div", "xbox-completion-wrap");
    completionWrap.appendChild(
      buildMeter("Completion", `${game.completion_percent ?? 0}%`, game.completion_percent ?? 0, "cyan")
    );
    telemetryRow.appendChild(completionWrap);

    body.appendChild(telemetryRow);

    const actionWrap = createEl("div", "xbox-card-action");
    const openBtn = createEl("button", "btn btn-secondary xbox-drawer-trigger mono");
    openBtn.type = "button";
    openBtn.disabled = !game && (!xbox.recent_games || xbox.recent_games.length === 0);
    openBtn.appendChild(createEl("span", "", "Achievements"));
    openBtn.appendChild(createEl("span", "", "→"));
    openBtn.addEventListener("click", () => {
      const targetId = game?.title_id || xbox.recent_games?.[0]?.title_id;
      if (targetId) {
        openXboxDrawer(targetId);
      }
    });
    actionWrap.appendChild(openBtn);
    body.appendChild(actionWrap);

    card.appendChild(body);
  } else {
    card.appendChild(
      createEl(
        "div",
        "fleet-offline-note mono",
        xbox.error || "No recent Xbox titles returned yet."
      )
    );
  }

  if (xbox.error && game) {
    card.appendChild(
      createEl("div", "fleet-offline-note mono", `Cached data · ${xbox.error}`)
    );
  }

  return card;
}

function renderGamingSection() {
  if (!els.xboxSlot) return;
  els.xboxSlot.replaceChildren(buildXboxCard());
  if (els.xboxUpdated) {
    const fetched = state.xbox?.fetched_at;
    els.xboxUpdated.textContent = fetched
      ? `${state.xbox?.cached ? "Cached" : "Updated"} ${formatTime(fetched)}`
      : "—";
  }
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
    const isReachable = Boolean(host.online || host.tailscale_reachable);
    if (isReachable) onlineCount += 1;

    if (host.id === "pixel" || host.platform === "android") {
      els.fleetGrid.appendChild(buildPixelCard(host));
      continue;
    }

    const card = createEl("article", "card fleet-card");
    card.dataset.device = host.id === "mac" ? "mac" : "surface";

    const top = createEl("div", "fleet-card-top");
    const identity = createEl("div", "fleet-identity");
    const nameRow = createEl("div", "fleet-name-row");
    nameRow.appendChild(
      createEl("span", `device-dot ${host.id === "mac" ? "device-dot-mac" : "device-dot-surface"}`)
    );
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
// Xbox Series X Summary & Achievements Drawer
// ---------------------------------------------------------------------------

async function loadXboxSummary(forceRefresh = false) {
  try {
    const query = forceRefresh ? "?refresh=true" : "";
    const data = await apiFetch(`/api/xbox/summary${query}`);
    state.xbox = data;
    state.xboxLoaded = true;
    renderGamingSection();
    if (state.xboxDrawerOpen) {
      renderXboxGamesRow();
    }
  } catch (error) {
    state.xboxLoaded = true;
    if (!state.xbox) {
      state.xbox = {
        configured: true,
        online: false,
        presence_state: "Unavailable",
        current_game: null,
        recent_games: [],
        error: error.message || "Unable to reach Xbox endpoint",
      };
    }
    renderGamingSection();
  }
}

function getXboxGameMeta(titleId) {
  const games = state.xbox?.recent_games || [];
  const found = games.find((g) => String(g.title_id) === String(titleId));
  if (found) return found;
  if (state.xbox?.current_game && String(state.xbox.current_game.title_id) === String(titleId)) {
    return state.xbox.current_game;
  }
  return null;
}

function renderXboxGamesRow() {
  if (!els.xboxGamesRow) return;
  els.xboxGamesRow.replaceChildren();
  const games = state.xbox?.recent_games || [];
  if (games.length === 0) {
    els.xboxGamesRow.appendChild(createEl("div", "empty-state", "No recent games available."));
    return;
  }

  for (const game of games) {
    const isActive = String(game.title_id) === String(state.xboxActiveTitleId);
    const chip = createEl("button", `xbox-game-chip ${isActive ? "active" : ""}`.trim());
    chip.type = "button";
    chip.setAttribute("role", "listitem");
    chip.title = game.name;
    chip.setAttribute("aria-pressed", String(isActive));

    if (game.cover_url) {
      const img = createEl("img", "xbox-game-chip-art");
      img.src = game.cover_url;
      img.alt = "";
      img.loading = "lazy";
      chip.appendChild(img);
    } else {
      chip.appendChild(createEl("div", "xbox-game-chip-art-fallback mono", "X"));
    }

    chip.appendChild(createEl("span", "xbox-game-chip-name", game.name));
    chip.appendChild(createEl("span", "xbox-game-chip-pct mono", `${game.completion_percent ?? 0}%`));

    chip.addEventListener("click", () => {
      if (String(state.xboxActiveTitleId) !== String(game.title_id)) {
        state.xboxActiveTitleId = game.title_id;
        renderXboxGamesRow();
        loadXboxAchievements(game.title_id, false);
      }
    });

    els.xboxGamesRow.appendChild(chip);
  }
}

function updateXboxTabSelection() {
  for (const tab of els.xboxTabs) {
    const selected = tab.dataset.tab === state.xboxActiveTab;
    tab.setAttribute("aria-selected", String(selected));
  }
}

function buildAchievementCard(ach, titleId) {
  const secretKey = `${titleId}:${ach.id}`;
  const isHiddenLocked = Boolean(ach.is_secret && ach.state !== "unlocked");
  const isRevealed = state.revealedSecrets.has(secretKey);

  const classes = ["xbox-ach-card"];
  if (ach.is_rare) classes.push("is-rare");
  if (ach.state === "locked") classes.push("is-locked");
  if (isHiddenLocked && !isRevealed) classes.push("is-secret-locked");

  const card = createEl("article", classes.join(" "));

  if (isHiddenLocked && !isRevealed) {
    card.appendChild(createEl("div", "xbox-ach-icon-placeholder mono", "?"));

    const content = createEl("div", "xbox-ach-content");
    const revealBtn = createEl("button", "xbox-secret-btn");
    revealBtn.type = "button";
    revealBtn.setAttribute("aria-expanded", "false");
    revealBtn.appendChild(createEl("span", "", "Hidden Achievement — Tap to reveal"));
    revealBtn.appendChild(
      createEl("span", "xbox-ach-gs mono", `${ach.gamerscore || 0} G`)
    );
    revealBtn.addEventListener("click", () => {
      state.revealedSecrets.add(secretKey);
      renderXboxDrawerBody();
    });
    content.appendChild(revealBtn);

    if (ach.is_rare && ach.rarity_percent !== null && ach.rarity_percent !== undefined) {
      const meta = createEl("div", "xbox-ach-meta mono");
      meta.appendChild(
        createEl("span", "xbox-rare-pill", `◆ ${Number(ach.rarity_percent).toFixed(1)}% Rare`)
      );
      content.appendChild(meta);
    }

    card.appendChild(content);
    return card;
  }

  if (ach.icon_url) {
    const img = createEl("img", "xbox-ach-icon");
    img.src = ach.icon_url;
    img.alt = "";
    img.loading = "lazy";
    card.appendChild(img);
  } else {
    card.appendChild(createEl("div", "xbox-ach-icon-placeholder mono", "★"));
  }

  const content = createEl("div", "xbox-ach-content");
  const top = createEl("div", "xbox-ach-top");
  top.appendChild(createEl("h3", "xbox-ach-name", ach.name));
  top.appendChild(createEl("span", "xbox-ach-gs mono", `${ach.gamerscore || 0} G`));
  content.appendChild(top);

  const descText =
    ach.state === "unlocked"
      ? ach.description
      : ach.locked_description || ach.description || "Unlock criteria hidden.";
  content.appendChild(createEl("p", "xbox-ach-desc", descText));

  if (ach.state === "in_progress" && ach.progress_percent !== null && ach.progress_percent !== undefined) {
    const progWrap = createEl("div", "xbox-ach-progress-wrap");
    const progLabel = createEl("div", "xbox-ach-progress-label mono");
    progLabel.appendChild(createEl("span", "", ach.progress_text || "In Progress"));
    progLabel.appendChild(createEl("span", "", `${ach.progress_percent}%`));
    const track = createEl("div", "meter-track");
    const fill = createEl("div", "meter-fill cyan");
    fill.style.width = `${Math.max(0, Math.min(100, ach.progress_percent))}%`;
    track.appendChild(fill);
    progWrap.appendChild(progLabel);
    progWrap.appendChild(track);
    content.appendChild(progWrap);
  }

  const meta = createEl("div", "xbox-ach-meta mono");
  if (ach.is_rare && ach.rarity_percent !== null && ach.rarity_percent !== undefined) {
    meta.appendChild(
      createEl("span", "xbox-rare-pill", `◆ ${Number(ach.rarity_percent).toFixed(1)}% Rare`)
    );
  } else if (ach.rarity_percent !== null && ach.rarity_percent !== undefined) {
    meta.appendChild(createEl("span", "", `${Number(ach.rarity_percent).toFixed(1)}% unlocked`));
  }

  if (ach.is_secret) {
    const secretTag = createEl("span", "xbox-secret-pill", "Secret");
    meta.appendChild(secretTag);
  }

  if (ach.state === "unlocked" && ach.unlocked_at) {
    meta.appendChild(createEl("span", "", `Unlocked ${formatDropDate(ach.unlocked_at)}`));
  }

  if (isHiddenLocked && isRevealed) {
    const hideBtn = createEl("button", "btn btn-ghost btn-compact mono", "Hide");
    hideBtn.type = "button";
    hideBtn.style.minHeight = "26px";
    hideBtn.style.padding = "0 8px";
    hideBtn.style.fontSize = "0.7rem";
    hideBtn.addEventListener("click", () => {
      state.revealedSecrets.delete(secretKey);
      renderXboxDrawerBody();
    });
    meta.appendChild(hideBtn);
  }

  if (meta.childNodes.length > 0) {
    content.appendChild(meta);
  }

  card.appendChild(content);
  return card;
}

function renderXboxDrawerBody() {
  if (!els.xboxDrawerBody) return;
  const titleId = state.xboxActiveTitleId;
  const gameMeta = getXboxGameMeta(titleId);
  const payload = state.xboxAchievements[titleId];

  if (els.xboxDrawerTitle) {
    els.xboxDrawerTitle.textContent = gameMeta?.name || "Xbox Achievements";
  }

  if (state.xboxLoadingTitleId === titleId && !payload) {
    if (els.xboxDrawerSubtitle) {
      els.xboxDrawerSubtitle.textContent = "Loading achievements…";
    }
    els.xboxDrawerBody.replaceChildren(
      createEl("div", "empty-state mono", "Loading achievements from OpenXBL…")
    );
    return;
  }

  if (!payload) {
    els.xboxDrawerBody.replaceChildren(
      createEl("div", "empty-state mono", "Select a game above to inspect achievements.")
    );
    return;
  }

  const counts = payload.counts || { in_progress: 0, locked: 0, unlocked: 0, total: 0, rare: 0 };
  if (els.xboxCountInProgress) els.xboxCountInProgress.textContent = String(counts.in_progress || 0);
  if (els.xboxCountLocked) els.xboxCountLocked.textContent = String(counts.locked || 0);
  if (els.xboxCountUnlocked) els.xboxCountUnlocked.textContent = String(counts.unlocked || 0);

  if (els.xboxDrawerSubtitle) {
    const parts = [];
    if (payload.total_gamerscore > 0) {
      parts.push(`${payload.current_gamerscore.toLocaleString()} / ${payload.total_gamerscore.toLocaleString()} G`);
      parts.push(`${payload.completion_percent}%`);
    }
    if (payload.playtime_display) {
      parts.push(payload.playtime_display);
    }
    if (payload.stale) {
      parts.push("cached");
    }
    els.xboxDrawerSubtitle.textContent = parts.join(" · ") || `${counts.total} achievements`;
  }

  updateXboxTabSelection();
  els.xboxDrawerBody.replaceChildren();

  if (payload.error && (!payload.achievements || payload.achievements.length === 0)) {
    els.xboxDrawerBody.appendChild(createEl("div", "empty-state mono", payload.error));
    return;
  }

  const filtered = (payload.achievements || []).filter(
    (ach) => ach.state === state.xboxActiveTab
  );

  if (filtered.length === 0) {
    const emptyLabels = {
      in_progress: "No achievements currently in progress for this title.",
      locked: "No locked achievements remaining — 100% complete!",
      unlocked: "No achievements unlocked yet for this title.",
    };
    els.xboxDrawerBody.appendChild(
      createEl("div", "empty-state mono", emptyLabels[state.xboxActiveTab] || "No achievements.")
    );
    return;
  }

  for (const ach of filtered) {
    els.xboxDrawerBody.appendChild(buildAchievementCard(ach, titleId));
  }
}

async function loadXboxAchievements(titleId, forceRefresh = false) {
  if (!titleId) return;
  state.xboxLoadingTitleId = titleId;
  if (els.xboxDrawerRefresh) {
    els.xboxDrawerRefresh.classList.add("btn-spin");
    els.xboxDrawerRefresh.disabled = true;
  }
  renderXboxDrawerBody();

  try {
    const query = forceRefresh ? "?refresh=true" : "";
    const data = await apiFetch(`/api/xbox/achievements/${encodeURIComponent(titleId)}${query}`);
    state.xboxAchievements[titleId] = data;

    // Pick a helpful default tab if current tab is empty on first load
    if (!forceRefresh && data.counts) {
      const currentCount = data.counts[state.xboxActiveTab] || 0;
      if (currentCount === 0) {
        if (data.counts.in_progress > 0) state.xboxActiveTab = "in_progress";
        else if (data.counts.unlocked > 0) state.xboxActiveTab = "unlocked";
        else if (data.counts.locked > 0) state.xboxActiveTab = "locked";
      }
    }
  } catch (error) {
    if (!state.xboxAchievements[titleId]) {
      state.xboxAchievements[titleId] = {
        title_id: titleId,
        achievements: [],
        counts: { in_progress: 0, locked: 0, unlocked: 0, total: 0, rare: 0 },
        error: error.message || "Failed to load achievements",
      };
    } else {
      showToast(error.message || "Failed to refresh achievements", "error");
    }
  } finally {
    if (state.xboxLoadingTitleId === titleId) {
      state.xboxLoadingTitleId = null;
    }
    if (els.xboxDrawerRefresh) {
      els.xboxDrawerRefresh.classList.remove("btn-spin");
      els.xboxDrawerRefresh.disabled = false;
    }
    if (state.xboxDrawerOpen && String(state.xboxActiveTitleId) === String(titleId)) {
      renderXboxDrawerBody();
    }
  }
}

function openXboxDrawer(titleId) {
  state.xboxDrawerOpen = true;
  state.xboxActiveTitleId = titleId;
  state.xboxActiveTab = "in_progress";
  document.body.classList.add("drawer-open");
  if (els.xboxDrawerBackdrop) els.xboxDrawerBackdrop.hidden = false;
  if (els.xboxDrawer) els.xboxDrawer.hidden = false;

  renderXboxGamesRow();
  loadXboxAchievements(titleId, false);
  if (els.xboxDrawerClose) {
    els.xboxDrawerClose.focus();
  }
}

function closeXboxDrawer() {
  state.xboxDrawerOpen = false;
  document.body.classList.remove("drawer-open");
  if (els.xboxDrawerBackdrop) els.xboxDrawerBackdrop.hidden = true;
  if (els.xboxDrawer) els.xboxDrawer.hidden = true;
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

  if (els.dropsToolbar) {
    els.dropsToolbar.hidden = total === 0;
  }

  els.dropsList.replaceChildren();

  if (filtered.length === 0) {
    const emptyMsg =
      total === 0
        ? "No drops yet — paste a snippet above to sync across your devices."
        : "No drops match the current filter.";
    els.dropsList.appendChild(createEl("div", "empty-state empty-state-compact", emptyMsg));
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

function clearLinkDropIndicators() {
  for (const el of els.linksList.querySelectorAll(".link-tile")) {
    el.classList.remove("drop-before", "drop-after");
  }
}

function categoryAccentColor(category) {
  const key = String(category || "").trim().toLowerCase();
  if (key.includes("dev") || key.includes("code") || key.includes("git")) return "var(--accent)";
  if (key.includes("net") || key.includes("tail") || key.includes("infra")) return "var(--cyan)";
  if (key.includes("media") || key.includes("plex") || key.includes("music")) return "var(--os-macos)";
  if (key.includes("game") || key.includes("xbox") || key.includes("play")) return "var(--status-healthy)";
  if (key.includes("ops") || key.includes("tool") || key.includes("admin")) return "var(--status-warn)";
  return "var(--accent)";
}

function isPublicHostname(hostname) {
  if (!hostname) return false;
  const h = hostname.toLowerCase();
  if (h === "localhost" || h.endsWith(".local") || h.endsWith(".ts.net")) return false;
  if (/^\d{1,3}(?:\.\d{1,3}){3}$/.test(h)) return false;
  return h.includes(".");
}

function buildLinkIcon(link) {
  const wrap = createEl("span", "link-icon-wrap");
  wrap.setAttribute("aria-hidden", "true");

  const dot = createEl("span", "link-cat-dot");
  dot.style.backgroundColor = categoryAccentColor(link.category);

  let hostname = "";
  try {
    hostname = new URL(link.url).hostname;
  } catch {
    hostname = "";
  }

  if (isPublicHostname(hostname)) {
    const img = createEl("img", "link-favicon");
    img.src = `https://www.google.com/s2/favicons?domain=${encodeURIComponent(hostname)}&sz=64`;
    img.alt = "";
    img.loading = "lazy";
    img.referrerPolicy = "no-referrer";
    img.addEventListener("error", () => {
      img.remove();
      wrap.appendChild(dot);
    });
    wrap.appendChild(img);
  } else {
    wrap.appendChild(dot);
  }

  return wrap;
}

function updateReorderToolbar() {
  const canReorder = state.links.length > 1;
  if (!canReorder && state.reorderingLinks) {
    state.reorderingLinks = false;
  }
  if (els.linksReorderHint) {
    els.linksReorderHint.hidden = !state.reorderingLinks;
  }
  if (els.toggleReorderLinks) {
    els.toggleReorderLinks.hidden = !canReorder;
    els.toggleReorderLinks.textContent = state.reorderingLinks ? "Done" : "Reorder";
    els.toggleReorderLinks.setAttribute("aria-pressed", String(state.reorderingLinks));
    els.toggleReorderLinks.classList.toggle("active", state.reorderingLinks);
  }
  els.linksList.classList.toggle("is-reordering", state.reorderingLinks);
}

async function persistLinkOrder(nextLinks, previousLinks, focusTarget = null) {
  state.links = nextLinks;
  renderLinks(focusTarget);

  const requestSeq = ++state.reorderRequestSeq;
  const ids = nextLinks.map((item) => item.id);

  try {
    const saved = await apiFetch("/api/links/reorder", {
      method: "PUT",
      body: JSON.stringify({ ids }),
    });
    if (requestSeq === state.reorderRequestSeq && Array.isArray(saved)) {
      state.links = saved;
      renderLinks(focusTarget);
    }
  } catch (err) {
    if (requestSeq === state.reorderRequestSeq) {
      state.links = previousLinks;
      renderLinks();
      showToast(err.message || "Failed to save link order", "error");
    }
  }
}

function moveLinkByOffset(linkId, delta, direction) {
  const index = state.links.findIndex((item) => item.id === linkId);
  if (index === -1) return;
  const targetIndex = index + delta;
  if (targetIndex < 0 || targetIndex >= state.links.length) return;

  const previousLinks = [...state.links];
  const nextLinks = [...state.links];
  const [moved] = nextLinks.splice(index, 1);
  nextLinks.splice(targetIndex, 0, moved);

  persistLinkOrder(nextLinks, previousLinks, { linkId, direction });
}

function moveLinkRelative(draggedId, targetId, position) {
  if (draggedId === targetId) return;
  const fromIndex = state.links.findIndex((item) => item.id === draggedId);
  const targetIndex = state.links.findIndex((item) => item.id === targetId);
  if (fromIndex === -1 || targetIndex === -1) return;

  const previousLinks = [...state.links];
  const nextLinks = [...state.links];
  const [moved] = nextLinks.splice(fromIndex, 1);
  const adjustedTargetIndex = nextLinks.findIndex((item) => item.id === targetId);
  const insertAt = position === "after" ? adjustedTargetIndex + 1 : adjustedTargetIndex;
  nextLinks.splice(insertAt, 0, moved);

  const unchanged = nextLinks.every((item, idx) => item.id === previousLinks[idx].id);
  if (unchanged) return;

  persistLinkOrder(nextLinks, previousLinks);
}

function renderLinks(focusTarget = null) {
  updateReorderToolbar();
  els.linksList.replaceChildren();

  if (state.links.length === 0) {
    els.linksList.appendChild(
      createEl("div", "empty-state", "No bookmarks yet. Click + Add Link to add a quick-launch tile.")
    );
    return;
  }

  let buttonToFocus = null;

  state.links.forEach((link, index) => {
    const tile = createEl("div", "link-tile");
    tile.dataset.linkId = String(link.id);
    tile.draggable = state.links.length > 1;

    if (state.reorderingLinks) {
      const grip = createEl("span", "link-drag-grip mono", "⋮⋮");
      grip.setAttribute("aria-hidden", "true");
      tile.appendChild(grip);
    }

    const anchor = createEl("a", "link-tile-anchor");
    anchor.href = link.url;
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    anchor.draggable = false;
    anchor.appendChild(buildLinkIcon(link));
    const copy = createEl("span", "link-tile-copy");
    copy.appendChild(createEl("span", "link-title", link.title));
    copy.appendChild(createEl("span", "link-host mono", extractHostname(link.url)));
    anchor.appendChild(copy);

    if (state.reorderingLinks) {
      anchor.addEventListener("click", (event) => {
        event.preventDefault();
      });
    }

    tile.appendChild(anchor);

    if (state.reorderingLinks) {
      const controls = createEl("div", "link-reorder-controls");

      const prevBtn = createEl("button", "link-move-btn", "←");
      prevBtn.type = "button";
      prevBtn.disabled = index === 0;
      prevBtn.setAttribute("aria-label", `Move ${link.title} earlier`);
      prevBtn.title = "Move earlier";
      prevBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        moveLinkByOffset(link.id, -1, "prev");
      });

      const nextBtn = createEl("button", "link-move-btn", "→");
      nextBtn.type = "button";
      nextBtn.disabled = index === state.links.length - 1;
      nextBtn.setAttribute("aria-label", `Move ${link.title} later`);
      nextBtn.title = "Move later";
      nextBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        moveLinkByOffset(link.id, 1, "next");
      });

      if (focusTarget && focusTarget.linkId === link.id) {
        if (focusTarget.direction === "prev" && !prevBtn.disabled) {
          buttonToFocus = prevBtn;
        } else if (focusTarget.direction === "next" && !nextBtn.disabled) {
          buttonToFocus = nextBtn;
        } else if (!prevBtn.disabled) {
          buttonToFocus = prevBtn;
        } else if (!nextBtn.disabled) {
          buttonToFocus = nextBtn;
        }
      }

      controls.appendChild(prevBtn);
      controls.appendChild(nextBtn);
      tile.appendChild(controls);
    } else {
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

      tile.appendChild(delBtn);
    }

    // Desktop drag-and-drop reordering
    tile.addEventListener("dragstart", (event) => {
      if (event.target instanceof HTMLElement && event.target.closest("button")) {
        event.preventDefault();
        return;
      }
      state.draggedLinkId = link.id;
      tile.classList.add("is-dragging");
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", String(link.id));
      }
    });

    tile.addEventListener("dragover", (event) => {
      if (state.draggedLinkId === null || state.draggedLinkId === link.id) {
        return;
      }
      event.preventDefault();
      if (event.dataTransfer) {
        event.dataTransfer.dropEffect = "move";
      }
      const rect = tile.getBoundingClientRect();
      const isAfter = event.clientX > rect.left + rect.width / 2;
      clearLinkDropIndicators();
      tile.classList.add(isAfter ? "drop-after" : "drop-before");
    });

    tile.addEventListener("dragleave", (event) => {
      if (!tile.contains(event.relatedTarget)) {
        tile.classList.remove("drop-before", "drop-after");
      }
    });

    tile.addEventListener("drop", (event) => {
      event.preventDefault();
      const draggedId =
        state.draggedLinkId !== null
          ? state.draggedLinkId
          : Number.parseInt(event.dataTransfer?.getData("text/plain") || "", 10);
      const isAfter = tile.classList.contains("drop-after");
      clearLinkDropIndicators();
      state.draggedLinkId = null;
      if (!Number.isNaN(draggedId) && draggedId !== link.id) {
        moveLinkRelative(draggedId, link.id, isAfter ? "after" : "before");
      }
    });

    tile.addEventListener("dragend", () => {
      state.draggedLinkId = null;
      tile.classList.remove("is-dragging");
      clearLinkDropIndicators();
    });

    els.linksList.appendChild(tile);
  });

  if (buttonToFocus) {
    buttonToFocus.focus();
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

  if (event.key === "Escape") {
    if (state.xboxDrawerOpen) {
      closeXboxDrawer();
      return;
    }
    if (document.activeElement === els.braveSearchInput) {
      els.braveSearchInput.blur();
    }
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

if (els.toggleReorderLinks) {
  els.toggleReorderLinks.addEventListener("click", () => {
    state.reorderingLinks = !state.reorderingLinks;
    renderLinks();
  });
}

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

if (els.xboxDrawerClose) {
  els.xboxDrawerClose.addEventListener("click", closeXboxDrawer);
}

if (els.xboxDrawerBackdrop) {
  els.xboxDrawerBackdrop.addEventListener("click", closeXboxDrawer);
}

if (els.xboxDrawerRefresh) {
  els.xboxDrawerRefresh.addEventListener("click", () => {
    if (state.xboxActiveTitleId) {
      loadXboxAchievements(state.xboxActiveTitleId, true);
    }
  });
}

for (const tab of els.xboxTabs) {
  tab.addEventListener("click", () => {
    const nextTab = tab.dataset.tab;
    if (nextTab && nextTab !== state.xboxActiveTab) {
      state.xboxActiveTab = nextTab;
      renderXboxDrawerBody();
    }
  });
}

async function refreshAll() {
  els.refreshBtn.classList.add("btn-spin");
  els.refreshBtn.disabled = true;
  try {
    await Promise.all([loadFleet(), loadXboxSummary(false), loadDrops(), loadLinks()]);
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
  state.xboxPollTimer = window.setInterval(() => {
    if (!document.hidden) {
      loadXboxSummary(false);
    }
  }, XBOX_POLL_INTERVAL_MS);
}

function stopPolling() {
  if (state.pollTimer !== null) {
    window.clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
  if (state.xboxPollTimer !== null) {
    window.clearInterval(state.xboxPollTimer);
    state.xboxPollTimer = null;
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

// ---------------------------------------------------------------------------
// Theme Switcher (Tokyo Storm default / Basalt alternate)
// ---------------------------------------------------------------------------

function getSavedTheme() {
  try {
    const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
    return saved === "basalt" ? "basalt" : "tokyo-storm";
  } catch (_) {
    return "tokyo-storm";
  }
}

function applyTheme(theme, persist = false) {
  const normalized = theme === "basalt" ? "basalt" : "tokyo-storm";
  if (normalized === "basalt") {
    document.documentElement.dataset.theme = "basalt";
  } else {
    delete document.documentElement.dataset.theme;
  }

  if (els.themeColorMeta) {
    els.themeColorMeta.setAttribute("content", THEME_META_COLORS[normalized]);
  }

  for (const btn of els.themeOptions) {
    btn.setAttribute("aria-pressed", String(btn.dataset.themeValue === normalized));
  }

  if (persist) {
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, normalized);
    } catch (_) {
      // Ignore storage errors in restricted contexts.
    }
  }
}

for (const btn of els.themeOptions) {
  btn.addEventListener("click", () => {
    applyTheme(btn.dataset.themeValue, true);
  });
}

applyTheme(getSavedTheme(), false);

// Initial bootstrap
refreshAll();
startPolling();
