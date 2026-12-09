(() => {
  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const META = window.CELESTIAL_META || { statuses: [], ratings: [], languages: [], genres: [], themes: [] };

  const state = {
    currentView: "overview",
    displayMode: "cards",
    page: 1,
    pages: 1,
    limit: 24,
    query: "",
    status: "ALL",
    rating: "ALL",
    tag: "ALL",
    favorite: null,
    needsReview: null,
    sort: "updated_desc",
    selectedIds: new Set(),
    guilds: [],
    statusChart: null,
    ratingChart: null,
    domainChart: null,
    novelsAbortController: null,
    lastFocusedElement: null,
  };

  function toast(message) {
    const container = document.getElementById("toast-container");
    if (!container) return;
    const el = document.createElement("div");
    el.className = "toast";
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => el.remove(), 3600);
  }

  async function apiFetch(url, options = {}) {
    const headers = Object.assign(
      { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
      options.headers || {}
    );
    const res = await fetch(url, Object.assign({}, options, { headers }));
    if (res.status === 401) {
      window.location.href = "/login";
      throw new Error("Session expired");
    }
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(errData.detail || `HTTP ${res.status}`);
    }
    return res.json();
  }

  function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function safeExternalUrl(url) {
    if (!url) return "#";
    const trimmed = String(url).trim();
    if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) {
      return trimmed;
    }
    return "#";
  }

  function animateCounter(el, targetValue) {
    if (!el) return;
    const target = Number(targetValue || 0);
    const start = Number(el.textContent.replace(/,/g, "")) || 0;
    if (start === target) {
      el.textContent = target.toLocaleString();
      return;
    }
    const duration = 450;
    const t0 = performance.now();
    function step(now) {
      const progress = Math.min((now - t0) / duration, 1);
      const eased = 1 - Math.pow(1 - progress, 3);
      const current = Math.round(start + (target - start) * eased);
      el.textContent = current.toLocaleString();
      if (progress < 1) requestAnimationFrame(step);
    }
    requestAnimationFrame(step);
  }

  // ---------------------------------------------------------------------------
  // Accessible Drawer & Modal Focus Helpers
  // ---------------------------------------------------------------------------

  function openOverlay(overlayEl, focusSelector) {
    if (!overlayEl) return;
    state.lastFocusedElement = document.activeElement;
    overlayEl.classList.remove("hidden");
    const target = focusSelector ? overlayEl.querySelector(focusSelector) : overlayEl.querySelector("button, input, select");
    if (target) setTimeout(() => target.focus(), 20);
  }

  function closeOverlays() {
    document.getElementById("novel-drawer")?.classList.add("hidden");
    document.getElementById("add-modal")?.classList.add("hidden");
    closeMobileSidebar();
    if (state.lastFocusedElement && typeof state.lastFocusedElement.focus === "function") {
      state.lastFocusedElement.focus();
      state.lastFocusedElement = null;
    }
  }

  // ---------------------------------------------------------------------------
  // Navigation & Preset Scopes
  // ---------------------------------------------------------------------------

  function closeMobileSidebar() {
    document.getElementById("sidebar")?.classList.remove("open");
    document.getElementById("sidebar-overlay")?.classList.add("hidden");
  }

  function switchView(viewName) {
    state.currentView = viewName;
    const viewLabels = {
      overview: "Command Center",
      library: "Novel Library",
      triage: "Triage Queue",
      reading: "Currently Reading",
      planned: "Planned Queue",
      completed: "Completed Library",
      favorites: "Favorites",
      mature: "Mature Vault",
      builder: "Server Builder",
      jobs: "Jobs & Backups",
      audit: "Audit Logs",
    };
    const label = viewName.startsWith("tag:")
      ? viewName.slice(4)
      : viewLabels[viewName] || "Control Center";
    document.title = `Celestial Archive | ${label}`;
    closeMobileSidebar();

    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === viewName);
    });

    const isTagPreset = viewName.startsWith("tag:");
    const isCatalogSubView =
      isTagPreset || ["library", "reading", "planned", "completed", "favorites", "mature"].includes(viewName);
    document.querySelectorAll(".view-panel").forEach((panel) => panel.classList.remove("active"));

    if (isCatalogSubView) {
      document.getElementById("view-library").classList.add("active");
      applyCatalogPreset(viewName);
      loadNovels();
    } else {
      const target = document.getElementById(`view-${viewName}`);
      if (target) target.classList.add("active");
      if (viewName === "overview" || viewName === "jobs" || viewName === "audit") {
        loadOverview();
      } else if (viewName === "triage") {
        loadTriageQueue();
      } else if (viewName === "builder") {
        loadBuilderPreview();
      }
    }
  }

  function applyCatalogPreset(preset) {
    state.page = 1;
    state.favorite = null;
    state.needsReview = null;
    state.status = "ALL";
    state.rating = "ALL";
    state.tag = "ALL";

    const titles = {
      library: "Master Novel Library",
      reading: "Currently Reading Shelf",
      planned: "Planned Reading Queue",
      completed: "Completed Library",
      favorites: "Starred Favorites",
      mature: "Mature & Explicit Vault",
    };

    if (preset === "reading") state.status = "Reading";
    else if (preset === "planned") state.status = "Planned";
    else if (preset === "completed") state.status = "Completed";
    else if (preset === "favorites") state.favorite = true;
    else if (preset === "mature") state.rating = "Mature";
    else if (preset.startsWith("tag:")) state.tag = preset.slice(4);

    const headingEl = document.getElementById("library-heading");
    if (headingEl) {
      headingEl.textContent = preset.startsWith("tag:")
        ? `Realm Collection: ${preset.slice(4)}`
        : titles[preset] || "Master Novel Library";
    }

    document.getElementById("filter-status").value = state.status;
    document.getElementById("filter-rating").value = state.rating;
    document.getElementById("filter-tag").value = state.tag;
    renderFilterChips();
  }

  function renderFilterChips() {
    const wrap = document.getElementById("active-filter-chips");
    if (!wrap) return;
    const chips = [];
    if (state.query) chips.push(`Query: "${state.query}"`);
    if (state.status !== "ALL") chips.push(`Status: ${state.status}`);
    if (state.rating !== "ALL") chips.push(`Rating: ${state.rating}`);
    if (state.tag !== "ALL") chips.push(`Tag: ${state.tag}`);
    if (state.favorite) chips.push("⭐ Favorites Only");
    wrap.innerHTML = chips.map((c) => `<span class="filter-chip">${escapeHtml(c)}</span>`).join("");
  }

  // ---------------------------------------------------------------------------
  // Overview & Charts
  // ---------------------------------------------------------------------------

  async function loadOverview() {
    const errBanner = document.getElementById("overview-error-banner");
    if (errBanner) errBanner.classList.add("hidden");

    try {
      const data = await apiFetch("/api/overview");
      const s = data.stats;

      animateCounter(document.getElementById("kpi-total"), s.total_novels);
      animateCounter(document.getElementById("kpi-classified"), s.classified_novels);
      animateCounter(document.getElementById("kpi-favorites"), s.favorites_count);
      animateCounter(document.getElementById("kpi-review"), s.needs_review_count);
      animateCounter(document.getElementById("kpi-broken"), s.broken_links_count);

      document.getElementById("nav-total-badge").textContent = s.total_novels;
      document.getElementById("nav-review-badge").textContent = s.needs_review_count;

      const pct = s.total_novels > 0 ? Math.round((s.classified_novels / s.total_novels) * 100) : 0;
      document.getElementById("classification-pct").textContent = `${pct}%`;
      document.getElementById("classification-bar").style.width = `${pct}%`;
      document.getElementById("classification-progressbar")?.setAttribute("aria-valuenow", String(pct));
      document.getElementById("classification-sub").textContent = `${s.classified_novels.toLocaleString()} of ${s.total_novels.toLocaleString()} novels classified`;

      state.guilds = data.guilds || [];
      const botPill = document.getElementById("bot-status-text");
      const botDot = document.getElementById("bot-status-dot");
      if (botPill) {
        const healthy = data.bot_ready && (data.db_ready !== false);
        if (botDot) botDot.classList.toggle("degraded", !healthy);
        botPill.textContent = data.bot_ready
          ? `Bot Online • ${state.guilds.length} Server${state.guilds.length === 1 ? "" : "s"}`
          : "Bot Syncing...";
      }

      renderCharts(s);

      const guildWrap = document.getElementById("connected-guilds-list");
      const guildSelect = document.getElementById("builder-guild-select");
      guildWrap.innerHTML = "";
      guildSelect.innerHTML = "";

      if (state.guilds.length === 0) {
        guildWrap.innerHTML = '<div class="state-empty"><h4>No Connected Servers</h4><p>Invite Celestial Archive Pro to a Discord server to manage its taxonomy.</p></div>';
      } else {
        state.guilds.forEach((g) => {
          const item = document.createElement("div");
          item.className = "triage-item";
          item.innerHTML = `<div><strong>${escapeHtml(g.name)}</strong> <span class="muted">(ID: ${escapeHtml(g.id)})</span></div>
            <div>Members: <strong>${g.member_count}</strong> • Channels: <strong>${g.channel_count}/500</strong></div>`;
          guildWrap.appendChild(item);

          const opt = document.createElement("option");
          opt.value = g.id;
          opt.textContent = `${g.name} (${g.channel_count}/500 ch)`;
          guildSelect.appendChild(opt);
        });
      }

      const feedEl = document.getElementById("overview-activity-feed");
      if (feedEl) {
        const recent = (data.recent_logs || []).slice(0, 5);
        feedEl.innerHTML = recent.length
          ? recent
              .map(
                (l) => `<div class="activity-row">
                  <span><strong>${escapeHtml(l.action)}</strong> <span class="muted">(${escapeHtml(l.entity_type)}:${escapeHtml(l.entity_id)})</span></span>
                  <span class="muted">${escapeHtml(l.created_at)}</span>
                </div>`
              )
              .join("")
          : '<p class="muted">No recent administrative actions recorded.</p>';
      }

      const jobsBody = document.getElementById("jobs-table-body");
      jobsBody.innerHTML = (data.recent_jobs || []).length
        ? (data.recent_jobs || [])
            .map(
              (j) => `<tr>
                <td>#${j.id}</td>
                <td>${escapeHtml(j.job_type)}</td>
                <td><strong>${escapeHtml(j.status)}</strong></td>
                <td>${j.items_processed}</td>
                <td>${escapeHtml(j.started_at)}</td>
              </tr>`
            )
            .join("")
        : '<tr><td colspan="5" class="muted">No background jobs recorded yet.</td></tr>';

      const auditBody = document.getElementById("audit-table-body");
      auditBody.innerHTML = (data.recent_logs || []).length
        ? (data.recent_logs || [])
            .map(
              (l) => `<tr>
                <td>#${l.id}</td>
                <td>${escapeHtml(l.actor_type)}:${escapeHtml(l.actor_id)}</td>
                <td><strong>${escapeHtml(l.action)}</strong></td>
                <td>${escapeHtml(l.entity_type)}:${escapeHtml(l.entity_id)}</td>
                <td class="muted">${escapeHtml(l.diff_json || "")}</td>
                <td>${escapeHtml(l.created_at)}</td>
              </tr>`
            )
            .join("")
        : '<tr><td colspan="6" class="muted">No audit events recorded yet.</td></tr>';
    } catch (err) {
      if (errBanner) {
        errBanner.innerHTML = `<span>Failed to load telemetry: ${escapeHtml(err.message)}</span>
          <button type="button" class="btn btn-sm btn-secondary" id="retry-overview-btn">Retry</button>`;
        errBanner.classList.remove("hidden");
        document.getElementById("retry-overview-btn")?.addEventListener("click", loadOverview);
      }
      toast(`Failed to load overview: ${err.message}`);
    }
  }

  function renderCharts(stats) {
    if (typeof Chart === "undefined") return;

    const statusCtx = document.getElementById("chart-status");
    const ratingCtx = document.getElementById("chart-rating");
    const domainCtx = document.getElementById("chart-domains");
    if (!statusCtx || !domainCtx) return;

    if (state.statusChart) state.statusChart.destroy();
    if (state.ratingChart) state.ratingChart.destroy();
    if (state.domainChart) state.domainChart.destroy();

    const commonDoughnutOpts = {
      responsive: true,
      maintainAspectRatio: false,
      cutout: "66%",
      plugins: { legend: { position: "bottom", labels: { color: "#94A3B8", boxWidth: 11, padding: 12 } } },
    };

    state.statusChart = new Chart(statusCtx, {
      type: "doughnut",
      data: {
        labels: Object.keys(stats.by_status || {}),
        datasets: [
          {
            data: Object.values(stats.by_status || {}),
            backgroundColor: ["#64748B", "#8B5CF6", "#D4A329", "#F59E0B", "#10B981", "#EF4444"],
            borderWidth: 0,
          },
        ],
      },
      options: commonDoughnutOpts,
    });

    if (ratingCtx) {
      state.ratingChart = new Chart(ratingCtx, {
        type: "doughnut",
        data: {
          labels: Object.keys(stats.by_rating || {}),
          datasets: [
            {
              data: Object.values(stats.by_rating || {}),
              backgroundColor: ["#10B981", "#3B82F6", "#F59E0B", "#EF4444"],
              borderWidth: 0,
            },
          ],
        },
        options: commonDoughnutOpts,
      });
    }

    const topDomains = (stats.by_domains || []).slice(0, 7);
    state.domainChart = new Chart(domainCtx, {
      type: "bar",
      data: {
        labels: topDomains.map((d) => d.domain),
        datasets: [
          {
            label: "Mirrors",
            data: topDomains.map((d) => d.c),
            backgroundColor: "#8B5CF6",
            borderRadius: 6,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          x: { ticks: { color: "#94A3B8" }, grid: { display: false } },
          y: { ticks: { color: "#94A3B8" }, beginAtZero: true, grid: { color: "rgba(148,163,184,0.12)" } },
        },
      },
    });
  }

  // ---------------------------------------------------------------------------
  // Novel Library Rendering & Bulk Actions
  // ---------------------------------------------------------------------------

  async function loadNovels() {
    if (state.novelsAbortController) {
      state.novelsAbortController.abort();
    }
    state.novelsAbortController = new AbortController();
    renderFilterChips();

    const container = document.getElementById("novels-container");
    if (state.displayMode === "cards") {
      container.className = "novels-grid";
      container.innerHTML = Array.from({ length: 8 })
        .map(() => '<div class="skeleton-card" aria-hidden="true"></div>')
        .join("");
    } else {
      container.className = "panel-card";
      container.innerHTML = '<p class="muted">Loading catalog records...</p>';
    }

    const params = new URLSearchParams({
      page: String(state.page),
      limit: String(state.limit),
      sort: state.sort,
    });
    if (state.query) params.set("q", state.query);
    if (state.status !== "ALL") params.set("status", state.status);
    if (state.rating !== "ALL") params.set("rating", state.rating);
    if (state.tag !== "ALL") params.set("tag", state.tag);
    if (state.favorite !== null) params.set("favorite", String(state.favorite));
    if (state.needsReview !== null) params.set("needs_review", String(state.needsReview));

    try {
      const data = await apiFetch(`/api/novels?${params.toString()}`, {
        signal: state.novelsAbortController.signal,
      });
      state.page = data.page;
      state.pages = data.pages;
      document.getElementById("page-info").textContent = `Page ${data.page} of ${data.pages} (${data.total.toLocaleString()} novels)`;
      document.getElementById("page-prev").disabled = state.page <= 1;
      document.getElementById("page-next").disabled = state.page >= state.pages;
      renderNovels(data.items || []);
    } catch (err) {
      if (err.name === "AbortError") return;
      container.className = "";
      container.innerHTML = `<div class="state-banner state-error" role="alert">
        <span>Error loading library: ${escapeHtml(err.message)}</span>
        <button type="button" class="btn btn-sm btn-secondary" id="retry-novels-btn">Retry</button>
      </div>`;
      document.getElementById("retry-novels-btn")?.addEventListener("click", loadNovels);
    }
  }

  function renderNovels(items) {
    const container = document.getElementById("novels-container");
    if (items.length === 0) {
      container.className = "";
      container.innerHTML = `
        <div class="state-empty">
          <h4>No Matching Novels</h4>
          <p style="margin-bottom:0.85rem;">No entries matched your active search or shelf filters.</p>
          <button type="button" class="btn btn-sm btn-secondary" id="reset-filters-btn">Reset All Filters</button>
        </div>`;
      document.getElementById("reset-filters-btn")?.addEventListener("click", () => {
        state.query = "";
        const searchInput = document.getElementById("global-search");
        if (searchInput) searchInput.value = "";
        switchView("library");
      });
      return;
    }

    if (state.displayMode === "table") {
      container.className = "panel-card table-wrap";
      container.innerHTML = `
        <table class="data-table">
          <thead>
            <tr>
              <th></th>
              <th>ID</th>
              <th>Title</th>
              <th>Status</th>
              <th>Rating</th>
              <th>Chapters</th>
              <th>Mirrors</th>
            </tr>
          </thead>
          <tbody>
            ${items
              .map(
                (n) => `<tr>
                  <td><input type="checkbox" class="row-cb" aria-label="Select ${escapeHtml(n.title)}" data-id="${n.id}" ${state.selectedIds.has(n.id) ? "checked" : ""}></td>
                  <td>#${n.id}</td>
                  <td><strong class="novel-link" tabindex="0" role="button" data-id="${n.id}" style="cursor:pointer">${n.is_favorite ? "⭐ " : ""}${n.track_updates ? "🔔 " : ""}${escapeHtml(n.title)}</strong></td>
                  <td>${escapeHtml(n.reading_status)}</td>
                  <td>${escapeHtml(n.content_rating)}</td>
                  <td>Ch. ${n.latest_chapter}</td>
                  <td>${(n.mirrors || []).length}</td>
                </tr>`
              )
              .join("")}
          </tbody>
        </table>`;
    } else {
      container.className = "novels-grid";
      container.innerHTML = items
        .map((n, idx) => {
          const ratingClass = n.content_rating.toLowerCase();
          const statusClass =
            n.reading_status === "Completed" ? "completed" : n.reading_status === "Reading" ? "reading" : "";
          const coverSafe = n.cover_url ? safeExternalUrl(n.cover_url) : "#";
          const coverHtml =
            coverSafe !== "#"
              ? `<img src="${escapeHtml(coverSafe)}" alt="" loading="lazy" />`
              : `<span class="muted">No Cover</span>`;
          const tagsPreview = [...(n.genres || []), ...(n.themes || [])]
            .slice(0, 3)
            .map((t) => `<span class="tag-pill">${escapeHtml(t)}</span>`)
            .join("");

          return `
            <article class="novel-card" style="animation-delay:${Math.min(idx * 25, 300)}ms">
              <div class="novel-cover-wrap">
                <input type="checkbox" class="novel-select-cb row-cb" aria-label="Select ${escapeHtml(n.title)}" data-id="${n.id}" ${state.selectedIds.has(n.id) ? "checked" : ""} />
                ${coverHtml}
                <div class="cover-gradient-overlay"></div>
                <span class="cover-chapter-pill">Ch. ${n.latest_chapter}</span>
              </div>
              <div class="novel-card-body">
                <div class="novel-card-title novel-link" tabindex="0" role="button" data-id="${n.id}">
                  ${n.is_favorite ? "⭐ " : ""}${n.track_updates ? "🔔 " : ""}${escapeHtml(n.title)}
                </div>
                <div class="novel-author-sub">${escapeHtml(n.author || "Unknown Author")}</div>
                <div class="badge-row">
                  <span class="tag-pill ${statusClass}">${escapeHtml(n.reading_status)}</span>
                  <span class="tag-pill ${ratingClass}">${escapeHtml(n.content_rating)}</span>
                  ${tagsPreview}
                </div>
                <div class="novel-card-footer">
                  <span>ID #${n.id}</span>
                  <span>${(n.mirrors || []).length} mirror(s)</span>
                </div>
              </div>
            </article>`;
        })
        .join("");
    }

    container.querySelectorAll(".novel-link").forEach((el) => {
      el.addEventListener("click", () => openNovelDrawer(Number(el.dataset.id)));
      el.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          openNovelDrawer(Number(el.dataset.id));
        }
      });
    });
    container.querySelectorAll(".row-cb").forEach((cb) => {
      cb.addEventListener("change", () => {
        const id = Number(cb.dataset.id);
        if (cb.checked) state.selectedIds.add(id);
        else state.selectedIds.delete(id);
        updateBulkBar();
      });
    });
  }

  function updateBulkBar() {
    const bar = document.getElementById("bulk-bar");
    const count = state.selectedIds.size;
    document.getElementById("bulk-count").textContent = String(count);
    bar.classList.toggle("hidden", count === 0);
  }

  // ---------------------------------------------------------------------------
  // Novel Detail Drawer (with Live Discord Embed Preview & Mirror Editing)
  // ---------------------------------------------------------------------------

  function updateDrawerDiscordPreview(novelId, slug) {
    const previewBox = document.getElementById("drawer-discord-preview");
    if (!previewBox) return;

    const title = document.getElementById("edit-title")?.value.trim() || "Untitled Novel";
    const status = document.getElementById("edit-status")?.value || "Unclassified";
    const rating = document.getElementById("edit-rating")?.value || "General";
    const chapter = Number(document.getElementById("edit-chapter")?.value || 0);
    const isFav = Boolean(document.getElementById("edit-favorite")?.checked);
    const isTracked = Boolean(document.getElementById("edit-track-updates")?.checked);
    const synopsis = document.getElementById("edit-synopsis")?.value.trim() || "No synopsis recorded yet.";

    previewBox.classList.remove("accent-gold", "accent-emerald", "accent-crimson");
    if (rating === "Explicit") previewBox.classList.add("accent-crimson");
    else if (isFav) previewBox.classList.add("accent-gold");
    else if (status === "Completed") previewBox.classList.add("accent-emerald");

    const prefix = `${isFav ? "⭐ " : ""}${isTracked ? "🔔 " : ""}`;
    previewBox.innerHTML = `
      <div class="discord-preview-eyebrow">LIVE DISCORD EMBED PREVIEW</div>
      <div class="discord-preview-title">${escapeHtml(prefix + title)}</div>
      <div class="discord-preview-desc">${escapeHtml(synopsis)}</div>
      <div class="discord-preview-fields">
        <div><div class="discord-preview-field-label">Shelf Status</div><div class="discord-preview-field-val">${escapeHtml(status)}</div></div>
        <div><div class="discord-preview-field-label">Content Rating</div><div class="discord-preview-field-val">${escapeHtml(rating)}</div></div>
        <div><div class="discord-preview-field-label">Latest Release</div><div class="discord-preview-field-val">Ch. ${chapter}</div></div>
      </div>
      <div class="discord-preview-footer">Celestial Archive Pro • ID #${novelId} • ${escapeHtml(slug)}${isTracked ? " • 🔔 Hourly Alerts ON" : ""}</div>
    `;
  }

  async function openNovelDrawer(novelId) {
    try {
      const novel = await apiFetch(`/api/novels/${novelId}`);
      document.getElementById("drawer-title").textContent = `#${novel.id} ${novel.title}`;
      const body = document.getElementById("drawer-body");

      const primaryMirror = (novel.mirrors || []).find((m) => m.is_primary) || (novel.mirrors || [])[0];
      const primaryUrlVal = primaryMirror ? primaryMirror.canonical_url : "";

      const statusOptions = META.statuses
        .map((s) => `<option value="${s}" ${novel.reading_status === s ? "selected" : ""}>${s}</option>`)
        .join("");
      const ratingOptions = META.ratings
        .map((r) => `<option value="${r}" ${novel.content_rating === r ? "selected" : ""}>${r}</option>`)
        .join("");

      const genreChecks = META.genres
        .map(
          (g) => `<label style="display:inline-flex;align-items:center;gap:4px;margin:3px 8px 3px 0;font-size:0.82rem;">
            <input type="checkbox" name="edit-genre" value="${g}" ${(novel.genres || []).includes(g) ? "checked" : ""}> ${g}
          </label>`
        )
        .join("");

      const themeChecks = META.themes
        .map(
          (t) => `<label style="display:inline-flex;align-items:center;gap:4px;margin:3px 8px 3px 0;font-size:0.82rem;">
            <input type="checkbox" name="edit-theme" value="${t}" ${(novel.themes || []).includes(t) ? "checked" : ""}> ${t}
          </label>`
        )
        .join("");

      const mirrorsHtml = (novel.mirrors || [])
        .map(
          (m) => `<div class="triage-item" style="padding:0.65rem;flex-direction:column;align-items:stretch;gap:0.5rem;">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:0.5rem;">
              <div style="min-width:0;flex:1;">
                <strong>${escapeHtml(m.domain)}</strong> ${m.is_primary ? '<span class="badge-pro">PRIMARY</span>' : ""}
                <div class="muted" style="word-break:break-all;margin-top:2px;">
                  <a href="${escapeHtml(safeExternalUrl(m.canonical_url))}" target="_blank" rel="noopener noreferrer" style="color:var(--gold);">${escapeHtml(m.canonical_url)}</a>
                </div>
                ${m.discovered_in_channel_name ? `<div class="muted" style="font-size:0.76rem;margin-top:2px;">Discovered in #${escapeHtml(m.discovered_in_channel_name)}</div>` : ""}
              </div>
              <div style="display:flex;gap:0.35rem;flex-shrink:0;flex-wrap:wrap;">
                <button type="button" class="btn btn-sm btn-secondary edit-mirror-btn" data-mid="${m.id}" data-url="${escapeHtml(m.canonical_url)}">Edit URL</button>
                ${!m.is_primary ? `<button type="button" class="btn btn-sm btn-secondary set-primary-btn" data-mid="${m.id}">Set Primary</button>` : ""}
                ${(novel.mirrors || []).length > 1 ? `<button type="button" class="btn btn-sm btn-crimson del-mirror-btn" data-mid="${m.id}" title="Remove Mirror">✕</button>` : ""}
              </div>
            </div>
          </div>`
        )
        .join("");

      body.innerHTML = `
        <div id="drawer-discord-preview" class="discord-preview-box"></div>
        <form id="drawer-edit-form">
          <div class="form-group">
            <label for="edit-primary-url">Primary Source / Chapter Link</label>
            <input type="url" id="edit-primary-url" value="${escapeHtml(primaryUrlVal)}" placeholder="https://example.com/novel/chapter-1" />
            <div class="muted" style="font-size:0.76rem;margin-top:3px;">Paste a new chapter URL or another site's link—automatically updates domain &amp; syncs Discord embeds.</div>
          </div>
          <div class="form-group">
            <label for="edit-title">Canonical Title</label>
            <input type="text" id="edit-title" value="${escapeHtml(novel.title)}" required />
          </div>
          <div class="form-group">
            <label for="edit-author">Author</label>
            <input type="text" id="edit-author" value="${escapeHtml(novel.author || "")}" />
          </div>
          <div class="form-group">
            <label for="edit-cover">Cover Image URL</label>
            <input type="url" id="edit-cover" value="${escapeHtml(novel.cover_url || "")}" />
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.75rem;">
            <div class="form-group">
              <label for="edit-status">Reading Status</label>
              <select id="edit-status">${statusOptions}</select>
            </div>
            <div class="form-group">
              <label for="edit-rating">Content Rating</label>
              <select id="edit-rating">${ratingOptions}</select>
            </div>
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:0.75rem;">
            <div class="form-group">
              <label for="edit-chapter">Latest Chapter</label>
              <input type="number" id="edit-chapter" value="${novel.latest_chapter}" min="0" />
            </div>
            <div class="form-group" style="display:flex;align-items:center;gap:0.55rem;padding-top:1.4rem;">
              <input type="checkbox" id="edit-favorite" style="width:auto;" ${novel.is_favorite ? "checked" : ""} />
              <label for="edit-favorite" style="margin:0;">⭐ Favorite</label>
            </div>
            <div class="form-group" style="display:flex;align-items:center;gap:0.55rem;padding-top:1.4rem;">
              <input type="checkbox" id="edit-track-updates" style="width:auto;" ${novel.track_updates ? "checked" : ""} />
              <label for="edit-track-updates" style="margin:0;">🔔 Hourly Alerts</label>
            </div>
          </div>
          <div class="form-group">
            <label>Genres</label>
            <div>${genreChecks}</div>
          </div>
          <div class="form-group">
            <label>Themes &amp; Tropes</label>
            <div>${themeChecks}</div>
          </div>
          <div class="form-group">
            <label for="edit-synopsis">Synopsis</label>
            <textarea id="edit-synopsis" rows="4">${escapeHtml(novel.synopsis || "")}</textarea>
          </div>
          <div style="display:flex;justify-content:space-between;gap:0.75rem;margin-top:1rem;">
            <button type="button" id="drawer-delete-btn" class="btn btn-crimson">Delete Novel</button>
            <button type="submit" class="btn btn-gold">Save &amp; Sync Discord</button>
          </div>
        </form>
        <hr style="border-color:var(--border-color);margin:1.25rem 0;" />
        <h4>Source Mirrors (${(novel.mirrors || []).length})</h4>
        <div style="margin-top:0.65rem;">${mirrorsHtml}</div>
      `;

      updateDrawerDiscordPreview(novel.id, novel.canonical_slug);
      ["edit-title", "edit-status", "edit-rating", "edit-chapter", "edit-favorite", "edit-track-updates", "edit-synopsis"].forEach((fieldId) => {
        document.getElementById(fieldId)?.addEventListener("input", () => updateDrawerDiscordPreview(novel.id, novel.canonical_slug));
        document.getElementById(fieldId)?.addEventListener("change", () => updateDrawerDiscordPreview(novel.id, novel.canonical_slug));
      });

      openOverlay(document.getElementById("novel-drawer"), "#drawer-close");

      document.getElementById("drawer-edit-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const selectedGenres = Array.from(body.querySelectorAll('input[name="edit-genre"]:checked')).map((c) => c.value);
        const selectedThemes = Array.from(body.querySelectorAll('input[name="edit-theme"]:checked')).map((c) => c.value);
        const newPrimaryUrl = document.getElementById("edit-primary-url").value.trim();

        const payloadBody = {
          title: document.getElementById("edit-title").value.trim(),
          author: document.getElementById("edit-author").value.trim() || null,
          cover_url: document.getElementById("edit-cover").value.trim() || null,
          reading_status: document.getElementById("edit-status").value,
          content_rating: document.getElementById("edit-rating").value,
          latest_chapter: Number(document.getElementById("edit-chapter").value || 0),
          is_favorite: document.getElementById("edit-favorite").checked,
          track_updates: document.getElementById("edit-track-updates").checked,
          needs_review: false,
          metadata_locked: true,
          genres: selectedGenres,
          themes: selectedThemes,
          synopsis: document.getElementById("edit-synopsis").value.trim() || null,
          sync_discord: true,
        };
        if (newPrimaryUrl) {
          payloadBody.primary_url = newPrimaryUrl;
        }

        try {
          await apiFetch(`/api/novels/${novel.id}`, {
            method: "PATCH",
            body: JSON.stringify(payloadBody),
          });
          toast("Saved & synchronized with Discord!");
          closeOverlays();
          loadNovels();
          loadOverview();
        } catch (err) {
          toast(`Save failed: ${err.message}`);
        }
      });

      document.getElementById("drawer-delete-btn").addEventListener("click", async () => {
        if (!confirm(`Permanently delete '${novel.title}'?`)) return;
        await apiFetch(`/api/novels/${novel.id}`, { method: "DELETE" });
        toast("Novel deleted.");
        closeOverlays();
        loadNovels();
        loadOverview();
      });

      body.querySelectorAll(".edit-mirror-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const currentUrl = btn.dataset.url || "";
          const nextUrl = prompt("Enter replacement URL for this mirror:", currentUrl);
          if (!nextUrl || nextUrl.trim() === currentUrl) return;
          try {
            await apiFetch(`/api/mirrors/${btn.dataset.mid}`, {
              method: "PATCH",
              body: JSON.stringify({ url: nextUrl.trim(), sync_discord: true }),
            });
            toast("Mirror URL updated & synced!");
            openNovelDrawer(novel.id);
            loadOverview();
          } catch (err) {
            toast(`Failed to update mirror: ${err.message}`);
          }
        });
      });

      body.querySelectorAll(".set-primary-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await apiFetch(`/api/mirrors/${btn.dataset.mid}/set-primary`, { method: "POST" });
          toast("Primary mirror updated & synced!");
          openNovelDrawer(novel.id);
        });
      });

      body.querySelectorAll(".del-mirror-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          if (!confirm("Remove this source mirror from the novel?")) return;
          await apiFetch(`/api/mirrors/${btn.dataset.mid}`, { method: "DELETE" });
          toast("Mirror removed.");
          openNovelDrawer(novel.id);
          loadOverview();
        });
      });
    } catch (err) {
      toast(`Failed to load novel details: ${err.message}`);
    }
  }

  // ---------------------------------------------------------------------------
  // Triage Queue
  // ---------------------------------------------------------------------------

  async function loadTriageQueue() {
    const list = document.getElementById("triage-list");
    list.innerHTML = '<p class="muted">Loading triage queue...</p>';
    try {
      const data = await apiFetch("/api/novels?needs_review=true&limit=50");
      const items = data.items || [];
      if (items.length === 0) {
        list.innerHTML = '<div class="state-empty"><h4>All Clear</h4><p>No novels currently require duplicate or metadata triage.</p></div>';
        return;
      }
      list.innerHTML = items
        .map(
          (n) => `<div class="triage-item">
            <div>
              <strong>#${n.id} ${escapeHtml(n.title)}</strong>
              <div class="muted">${escapeHtml(n.review_reason || "Flagged for manual verification")}</div>
            </div>
            <div style="display:flex;gap:0.5rem;flex-wrap:wrap;">
              <button type="button" class="btn btn-sm btn-secondary triage-inspect" data-id="${n.id}">Inspect / Edit</button>
              <button type="button" class="btn btn-sm btn-primary triage-merge" data-id="${n.id}">Merge Into ID...</button>
              <button type="button" class="btn btn-sm btn-emerald triage-approve" data-id="${n.id}">✓ Approve</button>
            </div>
          </div>`
        )
        .join("");

      list.querySelectorAll(".triage-inspect").forEach((btn) =>
        btn.addEventListener("click", () => openNovelDrawer(Number(btn.dataset.id)))
      );
      list.querySelectorAll(".triage-approve").forEach((btn) =>
        btn.addEventListener("click", async () => {
          await apiFetch(`/api/novels/${btn.dataset.id}`, {
            method: "PATCH",
            body: JSON.stringify({ needs_review: false, sync_discord: true }),
          });
          toast(`Approved #${btn.dataset.id}`);
          loadTriageQueue();
          loadOverview();
        })
      );
      list.querySelectorAll(".triage-merge").forEach((btn) =>
        btn.addEventListener("click", async () => {
          const sourceId = Number(btn.dataset.id);
          const targetRaw = prompt(`Enter canonical Target Novel ID to merge #${sourceId} into:`);
          if (!targetRaw) return;
          const targetId = Number(targetRaw);
          if (!targetId || targetId === sourceId) return;
          await apiFetch("/api/novels/merge", {
            method: "POST",
            body: JSON.stringify({ source_id: sourceId, target_id: targetId, sync_discord: true }),
          });
          toast(`Merged #${sourceId} into #${targetId}`);
          loadTriageQueue();
          loadOverview();
        })
      );
    } catch (err) {
      list.innerHTML = `<div class="state-banner state-error" role="alert">
        <span>Failed to load triage queue: ${escapeHtml(err.message)}</span>
        <button type="button" class="btn btn-sm btn-secondary" id="retry-triage-btn">Retry</button>
      </div>`;
      document.getElementById("retry-triage-btn")?.addEventListener("click", loadTriageQueue);
    }
  }

  // ---------------------------------------------------------------------------
  // Server Builder Studio
  // ---------------------------------------------------------------------------

  async function loadBuilderPreview(apply = false) {
    const guildId = document.getElementById("builder-guild-select").value;
    const box = document.getElementById("builder-report-box");
    if (!guildId) {
      box.innerHTML = '<div class="state-empty"><h4>No Server Selected</h4><p>Select a connected Discord server above to simulate or apply the 10-category library taxonomy.</p></div>';
      return;
    }
    box.innerHTML = `<p class="muted">${apply ? "Provisioning categories and channels..." : "Running capacity simulation..."}</p>`;
    try {
      const endpoint = apply
        ? `/api/guilds/${guildId}/builder-apply`
        : `/api/guilds/${guildId}/builder-preview`;
      const data = await apiFetch(endpoint, { method: apply ? "POST" : "GET" });
      const r = data.report;

      const itemsHtml = (r.plan_items || [])
        .map(
          (p) => `<tr>
            <td><strong>${escapeHtml(p.action)}</strong></td>
            <td>${escapeHtml(p.category_name)}</td>
            <td>#${escapeHtml(p.name)}</td>
            <td>${escapeHtml(p.item_type)}</td>
          </tr>`
        )
        .join("");

      box.innerHTML = `
        <div class="kpi-grid" style="margin-top:0.75rem;">
          <div class="kpi-card" style="cursor:default;"><div class="kpi-label">Current Channels</div><div class="kpi-value">${r.current_total_channels}</div></div>
          <div class="kpi-card" style="cursor:default;"><div class="kpi-label">To Create</div><div class="kpi-value text-gold">${r.channels_to_create}</div></div>
          <div class="kpi-card" style="cursor:default;"><div class="kpi-label">Reused Existing</div><div class="kpi-value text-emerald">${r.existing_reused ?? 0}</div></div>
          <div class="kpi-card" style="cursor:default;"><div class="kpi-label">Projected Total</div><div class="kpi-value">${r.projected_total_channels}/${r.safe_channel_cap}</div></div>
        </div>
        ${(r.warnings || []).map((w) => `<div class="alert-error">${escapeHtml(w)}</div>`).join("")}
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Action</th><th>Category</th><th>Channel</th><th>Type</th></tr></thead>
            <tbody>${itemsHtml}</tbody>
          </table>
        </div>
      `;
      if (apply) toast("10-Category Library Taxonomy applied!");
    } catch (err) {
      box.innerHTML = `<div class="alert-error" role="alert">Builder error: ${escapeHtml(err.message)}</div>`;
      toast(`Builder error: ${err.message}`);
    }
  }

  // ---------------------------------------------------------------------------
  // Event Listeners & Boot
  // ---------------------------------------------------------------------------

  document.querySelectorAll(".nav-item").forEach((btn) =>
    btn.addEventListener("click", () => switchView(btn.dataset.view))
  );

  document.querySelectorAll("[data-jump-view]").forEach((card) =>
    card.addEventListener("click", () => switchView(card.dataset.jumpView))
  );

  document.getElementById("mobile-menu-btn")?.addEventListener("click", () => {
    document.getElementById("sidebar")?.classList.toggle("open");
    document.getElementById("sidebar-overlay")?.classList.toggle("hidden");
  });

  document.getElementById("sidebar-overlay")?.addEventListener("click", closeMobileSidebar);

  document.getElementById("theme-toggle").addEventListener("click", () => {
    const html = document.documentElement;
    html.dataset.theme = html.dataset.theme === "dark" ? "light" : "dark";
  });

  document.getElementById("logout-btn").addEventListener("click", async () => {
    await apiFetch("/logout", { method: "POST" });
    window.location.href = "/login";
  });

  let searchTimer = null;
  const globalSearch = document.getElementById("global-search");
  globalSearch.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.query = globalSearch.value.trim();
      state.page = 1;
      const isCatalog =
        state.currentView.startsWith("tag:") ||
        ["library", "reading", "planned", "completed", "favorites", "mature"].includes(state.currentView);
      if (!isCatalog) {
        switchView("library");
      } else {
        loadNovels();
      }
    }, 280);
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
      e.preventDefault();
      globalSearch.focus();
    }
    if (e.key === "Escape") {
      closeOverlays();
    }
  });

  ["filter-status", "filter-rating", "filter-tag", "filter-sort"].forEach((id) => {
    document.getElementById(id).addEventListener("change", () => {
      state.status = document.getElementById("filter-status").value;
      state.rating = document.getElementById("filter-rating").value;
      state.tag = document.getElementById("filter-tag").value;
      state.sort = document.getElementById("filter-sort").value;
      state.page = 1;
      loadNovels();
    });
  });

  document.getElementById("mode-cards").addEventListener("click", () => {
    state.displayMode = "cards";
    document.getElementById("mode-cards").classList.add("active");
    document.getElementById("mode-table").classList.remove("active");
    loadNovels();
  });

  document.getElementById("mode-table").addEventListener("click", () => {
    state.displayMode = "table";
    document.getElementById("mode-table").classList.add("active");
    document.getElementById("mode-cards").classList.remove("active");
    loadNovels();
  });

  document.getElementById("page-prev").addEventListener("click", () => {
    if (state.page > 1) {
      state.page -= 1;
      loadNovels();
    }
  });

  document.getElementById("page-next").addEventListener("click", () => {
    if (state.page < state.pages) {
      state.page += 1;
      loadNovels();
    }
  });

  // Bulk operations
  document.getElementById("bulk-apply-btn").addEventListener("click", async () => {
    const ids = Array.from(state.selectedIds);
    if (ids.length === 0) return;
    const body = { novel_ids: ids, sync_discord: true };
    const st = document.getElementById("bulk-status").value;
    const rt = document.getElementById("bulk-rating").value;
    if (st) body.reading_status = st;
    if (rt) body.content_rating = rt;

    await apiFetch("/api/novels/bulk-classify", { method: "POST", body: JSON.stringify(body) });
    toast(`Updated ${ids.length} novel(s).`);
    state.selectedIds.clear();
    updateBulkBar();
    loadNovels();
    loadOverview();
  });

  document.getElementById("bulk-fav-btn").addEventListener("click", async () => {
    const ids = Array.from(state.selectedIds);
    if (ids.length === 0) return;
    await apiFetch("/api/novels/bulk-classify", {
      method: "POST",
      body: JSON.stringify({ novel_ids: ids, is_favorite: true, sync_discord: true }),
    });
    toast(`Marked ${ids.length} novel(s) as Favorite.`);
    state.selectedIds.clear();
    updateBulkBar();
    loadNovels();
  });

  document.getElementById("bulk-approve-btn").addEventListener("click", async () => {
    const ids = Array.from(state.selectedIds);
    if (ids.length === 0) return;
    await apiFetch("/api/novels/bulk-classify", {
      method: "POST",
      body: JSON.stringify({ novel_ids: ids, needs_review: false, sync_discord: true }),
    });
    toast(`Cleared review flag on ${ids.length} novel(s).`);
    state.selectedIds.clear();
    updateBulkBar();
    loadNovels();
    loadOverview();
  });

  document.getElementById("bulk-clear-btn")?.addEventListener("click", () => {
    state.selectedIds.clear();
    updateBulkBar();
    loadNovels();
  });

  // Drawer & Modal handlers
  document.getElementById("drawer-close").addEventListener("click", closeOverlays);
  document.getElementById("drawer-close-bg").addEventListener("click", closeOverlays);

  document.getElementById("open-add-modal").addEventListener("click", () =>
    openOverlay(document.getElementById("add-modal"), "#add-novel-url")
  );
  document.getElementById("close-add-modal").addEventListener("click", closeOverlays);
  document.getElementById("close-add-modal-x")?.addEventListener("click", closeOverlays);

  document.getElementById("add-novel-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = document.getElementById("submit-add-btn");
    const url = document.getElementById("add-novel-url").value.trim();
    const title = document.getElementById("add-novel-title").value.trim();
    if (btn) btn.disabled = true;
    try {
      const created = await apiFetch("/api/novels", {
        method: "POST",
        body: JSON.stringify({ url, title: title || null }),
      });
      toast(`Ingested #${created.id} ${created.title}`);
      document.getElementById("add-novel-form").reset();
      closeOverlays();
      loadOverview();
      if (state.currentView !== "overview") loadNovels();
    } catch (err) {
      toast(`Ingestion failed: ${err.message}`);
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  // Builder, Triage, Audit & Backup buttons
  document.getElementById("btn-builder-preview").addEventListener("click", () => loadBuilderPreview(false));
  document.getElementById("btn-builder-apply").addEventListener("click", () => loadBuilderPreview(true));
  document.getElementById("btn-builder-sync").addEventListener("click", async () => {
    const guildId = document.getElementById("builder-guild-select").value;
    if (!guildId) return;
    const res = await apiFetch(`/api/guilds/${guildId}/sync-all`, { method: "POST" });
    toast(`Synced novels (${res.mutations} Discord updates applied).`);
  });

  document.getElementById("btn-refresh-triage")?.addEventListener("click", loadTriageQueue);
  document.getElementById("btn-refresh-audit")?.addEventListener("click", loadOverview);

  document.getElementById("btn-run-backup").addEventListener("click", async () => {
    const res = await apiFetch("/api/ops/backup", { method: "POST" });
    document.getElementById("backup-status-msg").textContent = `Latest verified snapshot saved: ${res.backup_path}`;
    toast("Hot SQLite backup completed!");
  });

  // Initial load
  loadOverview();
})();