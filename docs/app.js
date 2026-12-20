(() => {
  const WATCH_KEY = "atlanta_build_watchlist_v1";
  const state = {
    staticMode: false,
    allProjects: [],
    watchlist: {},
    tab: "recent",
    days: 60,
    category: "all",
    jurisdiction: "all",
    min_value: "",
    search: "",
    has_contact: false,
    bbox: "",
    sort: "date_desc",
    limit: 200,
    offset: 0,
    view: "split",
    selectedId: null,
    currentDetail: null,
    total: 0,
    lastFiltered: [],
  };

  let map, clusterGroup;
  let searchTimer = null;

  const $ = (id) => document.getElementById(id);

  function loadLocalWatchlist() {
    try {
      state.watchlist = JSON.parse(localStorage.getItem(WATCH_KEY) || "{}") || {};
    } catch {
      state.watchlist = {};
    }
  }

  function saveLocalWatchlist() {
    try {
      localStorage.setItem(WATCH_KEY, JSON.stringify(state.watchlist));
    } catch {}
  }

  function fmtMoney(val) {
    const n = Number(val || 0);
    if (!n) return "—";
    if (n >= 1e9) return `$${(n / 1e9).toFixed(2)}B`;
    if (n >= 1e6) return `$${(n / 1e6).toFixed(1)}M`;
    if (n >= 1e3) return `$${Math.round(n / 1e3).toLocaleString()}K`;
    return `$${Math.round(n).toLocaleString()}`;
  }

  function fmtMoneyFull(val) {
    const n = Number(val || 0);
    if (!n) return "Not reported";
    return "$" + Math.round(n).toLocaleString();
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function stageBadge(stage) {
    if (stage === "Under Construction") {
      return `<span class="badge badge-uc">Under Construction</span>`;
    }
    if (stage === "Planning") {
      return `<span class="badge badge-plan">Planning</span>`;
    }
    return `<span class="badge badge-done">${esc(stage || "Completed")}</span>`;
  }

  function stageColor(stage, isWatched) {
    if (isWatched) return "#D97706";
    if (stage === "Under Construction") return "#0C4A3E";
    if (stage === "Planning") return "#2563EB";
    return "#6B7280";
  }

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  function initMap() {
    map = L.map("map", { zoomControl: true, preferCanvas: true }).setView([33.805, -84.365], 11);
    const streetLayer = L.tileLayer(
      "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
      { attribution: "Tiles &copy; Esri", maxZoom: 19 }
    );
    const satelliteLayer = L.tileLayer(
      "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
      { attribution: "Imagery &copy; Esri", maxZoom: 19 }
    );
    streetLayer.addTo(map);
    L.control.layers({ Streets: streetLayer, Satellite: satelliteLayer }, null, { position: "topleft" }).addTo(map);

    clusterGroup = L.markerClusterGroup({
      chunkedLoading: true,
      maxClusterRadius: 42,
      spiderfyOnMaxZoom: true,
    });
    map.addLayer(clusterGroup);
    setTimeout(() => map.invalidateSize(), 200);
  }

  function renderMapPoints(points) {
    clusterGroup.clearLayers();
    const markers = [];
    for (const p of points) {
      if (p.lat == null || p.lng == null) continue;
      const color = stageColor(p.stage, p.is_watched);
      const val = Number(p.job_value || 0);
      const radius = val >= 5000000 ? 9 : val >= 1000000 ? 7.5 : 6;
      const m = L.circleMarker([p.lat, p.lng], {
        radius,
        fillColor: color,
        color: "#FFFFFF",
        weight: 1.5,
        opacity: 1,
        fillOpacity: 0.9,
      });

      const valLine = val > 0 ? `<br><strong>${fmtMoney(val)}</strong>` : "";
      m.bindTooltip(
        `<div style="font-family:Inter,sans-serif;font-size:12px;">
          <strong>${esc(p.title || p.record_id)}</strong><br>
          <span style="color:#6A6C65">${esc(p.address || p.jurisdiction)}</span><br>
          ${esc(p.stage)} · ${esc(p.category)} · ${esc(p.opened_date || "")}${valLine}
        </div>`,
        { direction: "top", offset: [0, -6] }
      );
      m.on("click", () => openDetail(p.id));
      markers.push(m);
    }
    clusterGroup.addLayers(markers);
    $("map-counter").textContent = `Showing ${markers.length.toLocaleString()} pins`;
  }

  function buildQueryParams(includeLimit = true) {
    const params = new URLSearchParams();
    params.set("tab", state.tab);
    params.set("days", String(state.days));
    if (state.category && state.category !== "all") params.set("category", state.category);
    if (state.jurisdiction && state.jurisdiction !== "all") params.set("jurisdiction", state.jurisdiction);
    if (state.min_value) params.set("min_value", state.min_value);
    if (state.search.trim()) params.set("search", state.search.trim());
    if (state.has_contact) params.set("has_contact", "1");
    if (state.bbox) params.set("bbox", state.bbox);
    params.set("sort", state.sort);
    if (includeLimit) {
      params.set("limit", String(state.limit));
      params.set("offset", String(state.offset));
    }
    return params.toString();
  }

  function decorateStaticItem(p) {
    const w = state.watchlist[p.id];
    return {
      ...p,
      job_value: Number(p.job_value || 0),
      is_watched: w ? 1 : 0,
      note: w ? w.note || "" : "",
      status_tag: w ? w.status_tag || "Watching" : "Watching",
    };
  }

  function filterStaticProjects() {
    let cutoff = "";
    if (state.days > 0) {
      const d = new Date();
      d.setDate(d.getDate() - state.days);
      cutoff = d.toISOString().slice(0, 10);
    }
    let bbox = null;
    if (state.bbox) {
      const parts = state.bbox.split(",").map(Number);
      if (parts.length === 4 && parts.every((n) => !Number.isNaN(n))) {
        bbox = parts; // [south, west, north, east]
      }
    }
    const minVal = state.min_value ? Number(state.min_value) : 0;
    const q = state.search.trim().toLowerCase();

    const matched = [];
    for (const raw of state.allProjects) {
      const w = state.watchlist[raw.id];
      if (state.tab === "under_construction" && raw.stage !== "Under Construction") continue;
      if (state.tab === "planning" && raw.stage !== "Planning") continue;
      if (state.tab === "watched" && !w) continue;

      if (cutoff) {
        const dt = raw.opened_date || raw.status_date || "";
        if (!dt || dt < cutoff) continue;
      }
      if (state.category !== "all" && raw.category !== state.category) continue;
      if (state.jurisdiction !== "all" && raw.jurisdiction !== state.jurisdiction) continue;
      const val = Number(raw.job_value || 0);
      if (minVal > 0 && val < minVal) continue;
      if (state.has_contact && !raw.contact_phone && !raw.contact_email) continue;
      if (bbox) {
        if (raw.lat == null || raw.lng == null) continue;
        if (raw.lat < bbox[0] || raw.lat > bbox[2] || raw.lng < bbox[1] || raw.lng > bbox[3]) continue;
      }
      if (q) {
        const hay = `${raw.title || ""} ${raw.address || ""} ${raw.record_id || ""} ${raw.owner_name || ""} ${raw.applicant || ""} ${raw.parcel_id || ""} ${raw.work_type || ""} ${raw.contact_name || ""} ${raw.description || ""}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }
      matched.push(decorateStaticItem(raw));
    }

    const s = state.sort;
    matched.sort((a, b) => {
      if (s === "value_desc") return (b.job_value - a.job_value) || String(b.opened_date || "").localeCompare(String(a.opened_date || ""));
      if (s === "category_asc") return String(a.category || "").localeCompare(String(b.category || "")) || String(b.opened_date || "").localeCompare(String(a.opened_date || ""));
      if (s === "category_desc") return String(b.category || "").localeCompare(String(a.category || "")) || String(b.opened_date || "").localeCompare(String(a.opened_date || ""));
      if (s === "jurisdiction_asc") return String(a.jurisdiction || "").localeCompare(String(b.jurisdiction || "")) || String(b.opened_date || "").localeCompare(String(a.opened_date || ""));
      if (s === "title_asc") return String(a.title || "").toLowerCase().localeCompare(String(b.title || "").toLowerCase());
      if (s === "status_date_desc") return String(b.status_date || b.opened_date || "").localeCompare(String(a.status_date || a.opened_date || ""));
      return String(b.opened_date || b.status_date || "").localeCompare(String(a.opened_date || a.status_date || "")) || (b.job_value - a.job_value);
    });
    return matched;
  }

  function applyStatsUI(data) {
    $("count-recent").textContent = (data.recent_60d || 0).toLocaleString();
    $("count-uc").textContent = (data.under_construction || 0).toLocaleString();
    $("count-plan").textContent = (data.planning || 0).toLocaleString();
    $("count-all").textContent = (data.total || 0).toLocaleString();
    const watchedCnt = state.staticMode ? Object.keys(state.watchlist).length : (data.watched || 0);
    $("count-watched").textContent = watchedCnt.toLocaleString();

    if (data.last_sync) {
      const d = new Date(data.last_sync);
      $("last-sync-label").textContent = `Synced ${d.toLocaleDateString()} ${d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
    }

    const catSel = $("filter-category");
    if (catSel.options.length <= 1 && data.categories) {
      for (const c of data.categories) {
        const opt = document.createElement("option");
        opt.value = c.name;
        opt.textContent = `${c.name} (${c.count.toLocaleString()})`;
        catSel.appendChild(opt);
      }
    }

    const jurSel = $("filter-jurisdiction");
    if (jurSel.options.length <= 1 && data.jurisdictions) {
      for (const j of data.jurisdictions) {
        const opt = document.createElement("option");
        opt.value = j.name;
        opt.textContent = `${j.name} (${j.count.toLocaleString()})`;
        jurSel.appendChild(opt);
      }
    }
  }

  async function detectAndBoot() {
    loadLocalWatchlist();
    try {
      const res = await fetch("/api/stats");
      if (!res.ok) throw new Error("No local API");
      const data = await res.json();
      state.staticMode = false;
      applyStatsUI(data);
    } catch {
      // Static GitHub Pages mode
      state.staticMode = true;
      const syncBtn = $("btn-sync");
      if (syncBtn) {
        syncBtn.innerHTML = `<span class="sync-icon">✓</span> Auto-Synced Daily`;
        syncBtn.title = "GitHub Actions automatically syncs fresh Metro Atlanta permits every morning at 7 AM EST";
      }
      const bust = Date.now();
      const [statsRes, projRes] = await Promise.all([
        fetch(`./data/stats.json?t=${bust}`),
        fetch(`./data/projects.json?t=${bust}`),
      ]);
      const statsData = await statsRes.json();
      state.allProjects = await projRes.json();
      applyStatsUI(statsData);
    }
    await loadProjects(false);
  }

  async function loadStats() {
    if (state.staticMode) {
      $("count-watched").textContent = Object.keys(state.watchlist).length.toLocaleString();
      return;
    }
    const res = await fetch("/api/stats");
    const data = await res.json();
    applyStatsUI(data);
  }

  async function loadProjects(append = false) {
    if (!append) state.offset = 0;

    let data;
    if (state.staticMode) {
      const matched = filterStaticProjects();
      state.lastFiltered = matched;
      let totalVal = 0, ucCnt = 0, plCnt = 0;
      for (const p of matched) {
        totalVal += p.job_value || 0;
        if (p.stage === "Under Construction") ucCnt++;
        else if (p.stage === "Planning") plCnt++;
      }
      data = {
        total: matched.length,
        total_value: totalVal,
        under_construction_count: ucCnt,
        planning_count: plCnt,
        items: matched.slice(state.offset, state.offset + state.limit),
        map_points: matched,
      };
    } else {
      const res = await fetch(`/api/projects?${buildQueryParams(true)}`);
      data = await res.json();
    }

    state.total = data.total || 0;
    $("kpi-total").textContent = state.total.toLocaleString();
    $("kpi-value").textContent = fmtMoney(data.total_value);
    $("kpi-uc").textContent = (data.under_construction_count || 0).toLocaleString();
    $("kpi-plan").textContent = (data.planning_count || 0).toLocaleString();

    if (!append) {
      renderMapPoints(data.map_points || []);
      renderTable(data.items || [], false);
    } else {
      renderTable(data.items || [], true);
    }

    const shown = Math.min(state.offset + (data.items || []).length, state.total);
    $("table-showing").textContent = `Showing ${shown.toLocaleString()} of ${state.total.toLocaleString()} projects`;
    $("btn-load-more").classList.toggle("hidden", shown >= state.total);
  }

  function renderTable(items, append) {
    const tbody = $("table-body");
    if (!append) tbody.innerHTML = "";

    if (!append && items.length === 0) {
      tbody.innerHTML = `<tr><td colspan="8" class="empty-state">No projects match your current filters. Try widening the date window or resetting filters.</td></tr>`;
      return;
    }

    const frag = document.createDocumentFragment();
    for (const item of items) {
      const tr = document.createElement("tr");
      tr.dataset.id = item.id;
      if (item.id === state.selectedId) tr.classList.add("selected");

      const party = item.contact_name || item.owner_name || item.applicant || "—";
      const hasDirect = item.contact_phone || item.contact_email;
      const partyHtml = hasDirect
        ? `<div class="proj-title" style="max-width:140px;font-weight:500" title="${esc(party)}">${esc(party)}</div><span class="phone-pill">📞 ${esc(item.contact_phone || "Email")}</span>`
        : `<span class="muted">${esc(party)}</span>`;
      const tagPill = item.is_watched && item.status_tag ? ` <span class="badge" style="background:#FEF3C7;color:#92400E;font-size:10px">${esc(item.status_tag)}</span>` : "";

      tr.innerHTML = `
        <td style="text-align:center">
          <button class="star-btn ${item.is_watched ? "starred" : ""}" data-star-id="${esc(item.id)}" title="${item.is_watched ? "Remove from Tracked" : "Track project"}">
            ${item.is_watched ? "★" : "☆"}
          </button>
        </td>
        <td>
          <div class="proj-title" title="${esc(item.title)}">${esc(item.title || item.record_id)}${tagPill}</div>
          <div class="proj-addr" title="${esc(item.address)}">${esc(item.address || item.record_id)}</div>
        </td>
        <td>${stageBadge(item.stage)}</td>
        <td><span class="badge badge-cat">${esc(item.category)}</span></td>
        <td class="num mono">${fmtMoney(item.job_value)}</td>
        <td class="mono muted">${esc(item.opened_date || item.status_date || "—")}</td>
        <td>${esc(item.jurisdiction)}</td>
        <td style="max-width:145px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${partyHtml}</td>
      `;

      tr.addEventListener("click", (e) => {
        if (e.target.closest("[data-star-id]")) return;
        openDetail(item.id);
      });

      const starBtn = tr.querySelector("[data-star-id]");
      starBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        toggleStar(item.id, !starBtn.classList.contains("starred"), starBtn);
      });

      frag.appendChild(tr);
    }
    tbody.appendChild(frag);
  }

  async function saveWatchlistItem(projectId, starred, note, status_tag) {
    if (state.staticMode) {
      if (starred) {
        state.watchlist[projectId] = { note: note || "", status_tag: status_tag || "Watching", starred_at: new Date().toISOString() };
      } else {
        delete state.watchlist[projectId];
      }
      saveLocalWatchlist();
      return { ok: true, watched: Object.keys(state.watchlist).length };
    }
    const res = await fetch("/api/watchlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ project_id: projectId, starred, note, status_tag }),
    });
    return await res.json();
  }

  async function toggleStar(projectId, starred, btnEl = null) {
    const note = state.currentDetail?.id === projectId ? $("d-note-input").value : (state.watchlist[projectId]?.note || "");
    const status_tag = state.currentDetail?.id === projectId ? $("d-status-tag").value : (state.watchlist[projectId]?.status_tag || "Watching");
    const data = await saveWatchlistItem(projectId, starred, note, status_tag);
    if (data.ok) {
      $("count-watched").textContent = (data.watched || 0).toLocaleString();
      if (btnEl) {
        btnEl.classList.toggle("starred", starred);
        btnEl.textContent = starred ? "★" : "☆";
      }
      const rowStar = document.querySelector(`[data-star-id="${CSS.escape(projectId)}"]`);
      if (rowStar) {
        rowStar.classList.toggle("starred", starred);
        rowStar.textContent = starred ? "★" : "☆";
      }
      if (state.currentDetail && state.currentDetail.id === projectId) {
        state.currentDetail.is_watched = starred ? 1 : 0;
        updateDrawerStar(starred);
      }
      showToast(starred ? "Added to Tracked projects" : "Removed from Tracked projects");
      if (state.tab === "watched") loadProjects(false);
    }
  }

  function updateDrawerStar(starred) {
    const btn = $("d-star-btn");
    btn.classList.toggle("starred", starred);
    btn.textContent = starred ? "★ Tracking Project" : "☆ Track this project";
  }

  async function openDetail(projectId) {
    state.selectedId = projectId;
    document.querySelectorAll("#table-body tr.selected").forEach((el) => el.classList.remove("selected"));
    const row = document.querySelector(`#table-body tr[data-id="${CSS.escape(projectId)}"]`);
    if (row) row.classList.add("selected");

    const drawer = $("detail-drawer");
    drawer.classList.remove("hidden");
    $("d-title").textContent = "Loading project details...";
    $("d-specs").innerHTML = "";
    $("d-links").innerHTML = "";
    $("d-save-hint").textContent = "";

    let p;
    if (state.staticMode) {
      const found = state.allProjects.find((x) => x.id === projectId);
      if (!found) return;
      p = decorateStaticItem(found);
    } else {
      const res = await fetch(`/api/projects/${encodeURIComponent(projectId)}`);
      p = await res.json();
      if (p.error) return;
    }
    state.currentDetail = p;

    $("d-kicker").textContent = `${p.record_id} · ${p.source}`;
    $("d-title").textContent = p.title || p.record_id;
    $("d-address").textContent = [p.address, p.jurisdiction].filter(Boolean).join(" · ");
    $("d-badges").innerHTML = `${stageBadge(p.stage)} <span class="badge badge-cat">${esc(p.category)}</span> ${p.raw_status ? `<span class="badge badge-cat">${esc(p.raw_status)}</span>` : ""}`;
    $("d-value").textContent = fmtMoneyFull(p.job_value);
    $("d-opened").textContent = p.opened_date || "—";
    $("d-status-date").textContent = p.status_date || "—";

    updateDrawerStar(Boolean(p.is_watched));
    $("d-note-input").value = p.note || "";
    $("d-status-tag").value = p.status_tag || "Watching";

    const cCard = $("d-contact-card");
    if (p.contact_name || p.contact_phone || p.contact_email) {
      cCard.classList.remove("hidden");
      $("d-contact-name").textContent = p.contact_name || "Listed Contact";
      const cActions = [];
      if (p.contact_phone) {
        cActions.push(`<a class="btn btn-primary btn-sm" href="tel:${esc(p.contact_phone)}">📞 ${esc(p.contact_phone)}</a>`);
      }
      if (p.contact_email) {
        cActions.push(`<a class="btn btn-secondary btn-sm" href="mailto:${esc(p.contact_email)}">✉ ${esc(p.contact_email)}</a>`);
      }
      $("d-contact-actions").innerHTML = cActions.join("");
    } else {
      cCard.classList.add("hidden");
    }

    const dBox = $("d-desc-box");
    if (p.description) {
      dBox.classList.remove("hidden");
      $("d-desc-text").textContent = p.description;
    } else {
      dBox.classList.add("hidden");
    }

    const specs = [
      ["Work Type", p.work_type],
      ["Use Type", p.use_type],
      ["Square Footage", p.sq_ft ? `${Math.round(p.sq_ft).toLocaleString()} sq ft` : null],
      ["Units", p.units ? `${Number(p.units).toLocaleString()} units` : null],
      ["Jurisdiction", p.jurisdiction],
      ["Quadrant / Area", p.quadrant],
      ["Parcel ID", p.parcel_id],
      ["Owner of Record", p.owner_name],
      ["Owner Mailing", p.owner_mailing],
      ["Applicant", p.applicant],
      ["Acres Disturbed", p.acres ? `${p.acres} acres` : null],
      ["Coordinates", p.lat && p.lng ? `${Number(p.lat).toFixed(5)}, ${Number(p.lng).toFixed(5)}` : null],
    ].filter(([, v]) => v);

    $("d-specs").innerHTML = specs
      .map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`)
      .join("");

    const links = [];
    if (p.source_url) {
      links.push(`<a class="btn btn-primary btn-sm" href="${esc(p.source_url)}" target="_blank" rel="noopener">Open Official Record ↗</a>`);
    }
    if (p.street_view_url) {
      links.push(`<a class="btn btn-secondary btn-sm" href="${esc(p.street_view_url)}" target="_blank" rel="noopener">Street View ↗</a>`);
    }
    if (p.lat && p.lng) {
      links.push(`<a class="btn btn-secondary btn-sm" href="https://www.google.com/maps?q=${p.lat},${p.lng}" target="_blank" rel="noopener">Google Maps ↗</a>`);
      if (map) map.flyTo([p.lat, p.lng], Math.max(map.getZoom(), 14), { duration: 0.5 });
    }
    $("d-links").innerHTML = links.join("");
  }

  function exportStaticCsv() {
    const cols = [
      ["Record ID", "record_id"], ["Title", "title"], ["Stage", "stage"],
      ["Category", "category"], ["Work Type", "work_type"], ["Valuation ($)", "job_value"],
      ["Sq Ft", "sq_ft"], ["Units", "units"], ["Filed Date", "opened_date"],
      ["Status Date", "status_date"], ["Address", "address"], ["Jurisdiction", "jurisdiction"],
      ["Parcel ID", "parcel_id"], ["Owner of Record", "owner_name"],
      ["Contact / Contractor", "contact_name"], ["Phone", "contact_phone"],
      ["Email", "contact_email"], ["Pipeline Status", "status_tag"], ["Tracking Note", "note"],
    ];
    const csvCell = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const lines = [cols.map(([h]) => csvCell(h)).join(",")];
    for (const p of state.lastFiltered.slice(0, 5000)) {
      lines.push(cols.map(([, k]) => csvCell(p[k])).join(","));
    }
    const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "atlanta-construction-projects.csv";
    a.click();
    URL.revokeObjectURL(url);
  }

  function setDays(daysVal) {
    state.days = Number(daysVal);
    document.querySelectorAll("#days-pills .pill").forEach((p) => {
      p.classList.toggle("active", Number(p.dataset.days) === state.days);
    });
    if (![7, 14, 30, 60, 90, 180, 365, 0].includes(state.days)) {
      $("custom-days-input").value = String(state.days);
    } else {
      $("custom-days-input").value = "";
    }
    loadProjects(false);
  }

  function wireEvents() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.tab = btn.dataset.tab;
        if (state.tab === "recent") {
          if (state.days === 0) state.days = 60;
        } else {
          state.days = 0;
        }
        setDays(state.days);
      });
    });

    document.querySelectorAll(".view-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".view-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        $("workspace").className = `workspace view-${btn.dataset.view}`;
        setTimeout(() => map && map.invalidateSize(), 120);
      });
    });

    document.querySelectorAll("#days-pills .pill").forEach((pill) => {
      pill.addEventListener("click", () => setDays(pill.dataset.days));
    });

    $("custom-days-input").addEventListener("change", (e) => {
      const v = parseInt(e.target.value, 10);
      if (v > 0) setDays(v);
    });

    $("search-input").addEventListener("input", (e) => {
      state.search = e.target.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => loadProjects(false), 180);
    });

    $("filter-category").addEventListener("change", (e) => {
      state.category = e.target.value;
      loadProjects(false);
    });

    $("filter-jurisdiction").addEventListener("change", (e) => {
      state.jurisdiction = e.target.value;
      loadProjects(false);
    });

    $("filter-min-value").addEventListener("change", (e) => {
      state.min_value = e.target.value;
      loadProjects(false);
    });

    $("sort-select").addEventListener("change", (e) => {
      state.sort = e.target.value;
      loadProjects(false);
    });

    document.querySelectorAll(".data-table th.sortable").forEach((th) => {
      th.addEventListener("click", () => {
        const target = th.dataset.sort;
        if (target === "category_asc" && state.sort === "category_asc") {
          state.sort = "category_desc";
        } else {
          state.sort = target;
        }
        if ($("sort-select").querySelector(`option[value="${state.sort}"]`)) {
          $("sort-select").value = state.sort;
        }
        loadProjects(false);
      });
    });

    $("filter-has-contact").addEventListener("change", (e) => {
      state.has_contact = e.target.checked;
      loadProjects(false);
    });

    const areaBtn = $("btn-map-area");
    areaBtn.addEventListener("click", () => {
      if (state.bbox) {
        state.bbox = "";
        areaBtn.classList.remove("active");
        areaBtn.textContent = "⌖ Search this map area";
        loadProjects(false);
      } else if (map) {
        const b = map.getBounds();
        state.bbox = [
          b.getSouth().toFixed(5),
          b.getWest().toFixed(5),
          b.getNorth().toFixed(5),
          b.getEast().toFixed(5),
        ].join(",");
        areaBtn.classList.add("active");
        areaBtn.textContent = "✓ Map area filter active (Clear)";
        loadProjects(false);
      }
    });

    $("btn-reset").addEventListener("click", () => {
      state.category = "all";
      state.jurisdiction = "all";
      state.min_value = "";
      state.search = "";
      state.has_contact = false;
      state.bbox = "";
      state.sort = "date_desc";
      state.days = state.tab === "recent" ? 60 : 0;
      $("filter-category").value = "all";
      $("filter-jurisdiction").value = "all";
      $("filter-min-value").value = "";
      $("search-input").value = "";
      $("filter-has-contact").checked = false;
      areaBtn.classList.remove("active");
      areaBtn.textContent = "⌖ Search this map area";
      $("sort-select").value = "date_desc";
      setDays(state.days);
    });

    $("btn-load-more").addEventListener("click", () => {
      state.offset += state.limit;
      loadProjects(true);
    });

    $("btn-close-drawer").addEventListener("click", () => {
      $("detail-drawer").classList.add("hidden");
    });

    $("d-star-btn").addEventListener("click", () => {
      if (!state.currentDetail) return;
      toggleStar(state.currentDetail.id, !state.currentDetail.is_watched);
    });

    $("d-save-note").addEventListener("click", async () => {
      if (!state.currentDetail) return;
      const note = $("d-note-input").value;
      const status_tag = $("d-status-tag").value;
      const data = await saveWatchlistItem(state.currentDetail.id, true, note, status_tag);
      if (data.ok) {
        state.currentDetail.is_watched = 1;
        state.currentDetail.note = note;
        state.currentDetail.status_tag = status_tag;
        updateDrawerStar(true);
        $("count-watched").textContent = (data.watched || 0).toLocaleString();
        $("d-save-hint").textContent = "Saved ✓";
        showToast(`Saved (${status_tag})`);
      }
    });

    $("btn-export").addEventListener("click", () => {
      if (state.staticMode) {
        exportStaticCsv();
      } else {
        window.location.href = `/api/export.csv?${buildQueryParams(false)}`;
      }
    });

    $("btn-sync").addEventListener("click", async () => {
      if (state.staticMode) {
        showToast("Live data auto-syncs daily at 7 AM EST via GitHub Actions.");
        return;
      }
      const btn = $("btn-sync");
      btn.disabled = true;
      btn.textContent = "Syncing live APIs...";
      try {
        const res = await fetch("/api/sync", { method: "POST" });
        const data = await res.json();
        if (data.status === "completed") {
          showToast(`Synced! ${data.total_in_db.toLocaleString()} projects in database.`);
          await loadStats();
          await loadProjects(false);
        } else {
          showToast("Sync already running or failed.");
        }
      } catch (e) {
        showToast("Sync error: " + e.message);
      } finally {
        btn.disabled = false;
        btn.innerHTML = `<span class="sync-icon">↻</span> Sync Live Data`;
      }
    });
  }

  initMap();
  wireEvents();
  detectAndBoot();
})();
