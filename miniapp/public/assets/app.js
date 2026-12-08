(() => {
  const tg = window.Telegram?.WebApp;
  if (tg) {
    tg.ready();
    tg.expand();
    try {
      tg.setHeaderColor("#F2F2F7");
      tg.setBackgroundColor("#F2F2F7");
    } catch (_) {}
  }

  const WINDOW_STORE_KEY = "trustnews.windowDays.v1";
  const WINDOW_VALUES = new Set(["7", "14", "30", "all"]);
  const VIEW_STORE_KEY = "trustnews.activeView.v1";
  const VIEW_VALUES = new Set(["status", "graph", "timeline", "people", "history"]);

  function readStoredWindow() {
    try {
      const raw = String(localStorage.getItem(WINDOW_STORE_KEY) || "").trim();
      if (WINDOW_VALUES.has(raw)) return raw;
    } catch (_) {}
    return "7";
  }

  function saveStoredWindow(value) {
    try {
      localStorage.setItem(WINDOW_STORE_KEY, String(value));
    } catch (_) {}
  }

  function readStoredView() {
    // Prefer URL hash so refresh / deep-link lands on the same page
    try {
      const hash = String(location.hash || "").replace(/^#/, "").split("?")[0].trim();
      if (VIEW_VALUES.has(hash)) return { view: hash, historyIso: null };
      // #history/2024-06-06 style
      if (hash.startsWith("history/")) {
        const iso = hash.slice("history/".length).trim().toUpperCase();
        if (/^[A-Z]{2}$/.test(iso)) return { view: "history", historyIso: iso };
        return { view: "history", historyIso: null };
      }
    } catch (_) {}
    try {
      const raw = JSON.parse(localStorage.getItem(VIEW_STORE_KEY) || "null");
      if (raw && VIEW_VALUES.has(raw.view)) {
        return {
          view: raw.view,
          historyIso: raw.view === "history" ? raw.historyIso || null : null,
        };
      }
      // Legacy plain string
      if (typeof raw === "string" && VIEW_VALUES.has(raw)) {
        return { view: raw, historyIso: null };
      }
    } catch (_) {}
    try {
      const plain = String(localStorage.getItem(VIEW_STORE_KEY) || "").trim();
      if (VIEW_VALUES.has(plain)) return { view: plain, historyIso: null };
    } catch (_) {}
    return { view: "status", historyIso: null };
  }

  function saveStoredView(view, historyIso = null) {
    if (!VIEW_VALUES.has(view)) return;
    try {
      localStorage.setItem(
        VIEW_STORE_KEY,
        JSON.stringify({
          view,
          historyIso: view === "history" ? historyIso || null : null,
          savedAt: Date.now(),
        })
      );
    } catch (_) {}
    try {
      const nextHash =
        view === "history" && historyIso
          ? `#history/${historyIso}`
          : `#${view}`;
      if (location.hash !== nextHash) {
        history.replaceState(null, "", nextHash);
      }
    } catch (_) {}
  }

  /** @type {"7"|"14"|"30"|"all"} */
  let windowKey = readStoredWindow();
  /** API / file key: 0 = تمام مدت */
  let days = windowKey === "all" ? 0 : Number(windowKey) || 7;
  let rawData = null;
  /** Actors toggled OFF in the legend — default is visible. */
  const actorOff = new Set();
  /** Manual order inside each region bucket: { me: ['iran', …], … } */
  let actorOrder = {};
  let kind = "all";
  let minStrength = 0;
  /** @type {null | {a:string,b:string,aFa:string,bFa:string,kind:string,stance:string,analysisIds:number[],news:any[]}} */
  let timelinePairFilter = null;
  /** @type {null | {personId:string,nameFa:string,analysisIds:number[]}} */
  let timelinePersonFilter = null;
  let selectedEdge = null;
  let selectedNode = null;
  let historyIso = null;
  let historySearchQ = "";
  /** @type {"search"|"list"} */
  let historyMode = "search";
  const HISTORY_CACHE = new Map();
  const PEOPLE_CACHE_KEY = "trustnews.peopleProfiles.v1";
  const PEOPLE_CACHE_TTL_MS = 12 * 60 * 60 * 1000; // 12h — specs/avatars don't need re-fetch
  const AVATAR_CACHE = "trustnews-avatars-v1";
  const SITUATION_CACHE_PREFIX = "trustnews.situation.v1.";
  const SITUATION_CACHE_TTL_MS = 5 * 60 * 1000; // 5m for full board payload
  const actorSortables = [];
  const ACTOR_STORE_KEY = "trustnews.actorLayout.v1";

  // Seed regions → display buckets the user asked for
  const REGION_BUCKET = {
    gulf: "me",
    levant: "me",
    europe: "europe",
    east: "asia",
    south: "asia",
    west: "west",
    other: "other",
  };
  const REGION_FA = {
    me: "خاورمیانه",
    europe: "اروپا",
    asia: "آسیا",
    west: "غرب",
    other: "سایر",
  };
  const REGION_ORDER = ["me", "europe", "asia", "west", "other"];

  function loadActorLayout() {
    try {
      const raw = localStorage.getItem(ACTOR_STORE_KEY);
      if (!raw) return;
      const data = JSON.parse(raw);
      actorOff.clear();
      for (const id of data.off || []) actorOff.add(id);
      actorOrder = data.order && typeof data.order === "object" ? data.order : {};
    } catch (_) {
      actorOrder = {};
    }
  }

  function saveActorLayout() {
    try {
      localStorage.setItem(
        ACTOR_STORE_KEY,
        JSON.stringify({
          off: [...actorOff],
          order: actorOrder,
        })
      );
    } catch (_) {}
  }

  function actorBucket(node) {
    const raw = (node.region || node.group || "other").toLowerCase();
    return REGION_BUCKET[raw] || "other";
  }

  function sortCandidates(list, bucket) {
    const pref = actorOrder[bucket] || [];
    const rank = new Map(pref.map((id, i) => [id, i]));
    return [...list].sort((a, b) => {
      const ra = rank.has(a.id) ? rank.get(a.id) : 1000;
      const rb = rank.has(b.id) ? rank.get(b.id) : 1000;
      if (ra !== rb) return ra - rb;
      return (b.activation || 0) - (a.activation || 0);
    });
  }

  loadActorLayout();

  const graph = new window.TrustNeuralGraph(document.getElementById("neural"));

  const el = {
    topMetrics: document.getElementById("topMetrics"),
    tmStatus: document.getElementById("tmStatus"),
    band: document.getElementById("band"),
    pct: document.getElementById("pct"),
    windows: document.getElementById("windows"),
    graphHint: document.getElementById("graphHint"),
    synapseChip: document.getElementById("synapseChip"),
    matches: document.getElementById("matches"),
    hormuz: document.getElementById("hormuz"),
    drivers: document.getElementById("drivers"),
    timeline: document.getElementById("timeline"),
    timelineTitle: document.getElementById("timelineTitle"),
    timelineClear: document.getElementById("timelineClear"),
    timelineFilterBar: document.getElementById("timelineFilterBar"),
    timelineFilterLabel: document.getElementById("timelineFilterLabel"),
    timelineFilterCount: document.getElementById("timelineFilterCount"),
    peopleList: document.getElementById("peopleList"),
    peopleChip: document.getElementById("peopleChip"),
    edgeSheet: document.getElementById("edgeSheet"),
    edgeSheetPair: document.getElementById("edgeSheetPair"),
    edgeSheetKind: document.getElementById("edgeSheetKind"),
    edgeSheetMeta: document.getElementById("edgeSheetMeta"),
    edgeSheetCta: document.getElementById("edgeSheetCta"),
    edgeSheetClose: document.getElementById("edgeSheetClose"),
    disclaimer: document.getElementById("disclaimer"),
    briefChip: document.getElementById("briefChip"),
    briefHeadline: document.getElementById("briefHeadline"),
    briefNarrative: document.getElementById("briefNarrative"),
    briefShifts: document.getElementById("briefShifts"),
    briefLinks: document.getElementById("briefLinks"),
    briefRisk: document.getElementById("briefRisk"),
    actorLegend: document.getElementById("actorLegend"),
    minStrength: document.getElementById("minStrength"),
    minStrengthVal: document.getElementById("minStrengthVal"),
    strengthClear: document.getElementById("strengthClear"),
    activeFilters: document.getElementById("activeFilters"),
    dock: document.getElementById("dock"),
    jumpStrip: document.getElementById("jumpStrip"),
    jumpGraphMeta: document.getElementById("jumpGraphMeta"),
    jumpRelMeta: document.getElementById("jumpRelMeta"),
    jumpTlMeta: document.getElementById("jumpTlMeta"),
    jumpPeopleMeta: document.getElementById("jumpPeopleMeta"),
    jumpHistoryMeta: document.getElementById("jumpHistoryMeta"),
    timelineSub: document.getElementById("timelineSub"),
    graphTip: document.querySelector(".graph-tip"),
    nodeSheet: document.getElementById("nodeSheet"),
    nodeSheetTitle: document.getElementById("nodeSheetTitle"),
    nodeSheetKind: document.getElementById("nodeSheetKind"),
    nodeSheetMeta: document.getElementById("nodeSheetMeta"),
    nodeSheetCta: document.getElementById("nodeSheetCta"),
    nodeSheetClose: document.getElementById("nodeSheetClose"),
    historyList: document.getElementById("historyList"),
    historyChip: document.getElementById("historyChip"),
    historySearch: document.getElementById("historySearch"),
    historySearchWrap: document.getElementById("historySearchWrap"),
    historyBrowseSub: document.getElementById("historyBrowseSub"),
    historyListPanel: document.getElementById("historyListPanel"),
    historyDetailPanel: document.getElementById("historyDetailPanel"),
    historyDetail: document.getElementById("historyDetail"),
    historyDetailTitle: document.getElementById("historyDetailTitle"),
    historyDetailSub: document.getElementById("historyDetailSub"),
    historyBack: document.getElementById("historyBack"),
    methodSheet: document.getElementById("methodSheet"),
    methodSheetBody: document.getElementById("methodSheetBody"),
    methodSheetTitle: document.getElementById("methodSheetTitle"),
    methodSheetSub: document.getElementById("methodSheetSub"),
    methodSheetKicker: document.getElementById("methodSheetKicker"),
    methodSheetClose: document.getElementById("methodSheetClose"),
    methodSheetBackdrop: document.getElementById("methodSheetBackdrop"),
    methodOpen: document.getElementById("methodOpen"),
  };

  function emptyState({ title, hint, actionLabel, actionView }) {
    const action = actionLabel && actionView
      ? `<button type="button" class="empty-action" data-jump="${escAttr(actionView)}">${esc(actionLabel)}</button>`
      : "";
    return `<div class="empty-state">
      <strong>${esc(title)}</strong>
      ${hint ? `<p>${esc(hint)}</p>` : ""}
      ${action}
    </div>`;
  }

  function setView(name, opts = {}) {
    const scrollTop = opts.scrollTop !== false;
    const persist = opts.persist !== false;
    // Legacy "relations" tab now lives under the graph page
    if (name === "relations") {
      name = "graph";
      opts.anchorId = opts.anchorId || "graphRelations";
    }
    if (!VIEW_VALUES.has(name)) name = "status";
    const anchorId = opts.anchorId || null;
    const views = document.querySelectorAll(".view");
    for (const v of views) {
      const on = v.dataset.view === name;
      v.classList.toggle("is-active", on);
      v.hidden = !on;
    }
    if (el.dock) {
      for (const btn of el.dock.querySelectorAll(".dock-item")) {
        btn.classList.toggle("active", btn.dataset.view === name);
      }
    }
    if (name === "graph") {
      if (rawData) renderMatches(rawData);
      requestAnimationFrame(() => {
        try {
          graph.resize();
          setTimeout(() => {
            try {
              graph.resize();
              // Second pass after CSS layout settles (hidden → visible)
              if (graph.map) graph.map.invalidateSize({ animate: false });
            } catch (_) {}
          }, 120);
        } catch (_) {}
      });
    }
    if (name === "timeline") renderTimeline();
    if (name === "people") renderPeopleList();
    if (name === "history") {
      // Dock / jump → browse (search by default). Detail only when ISO requested.
      if (opts.historyIso) {
        historyIso = opts.historyIso;
        showHistoryDetail(opts.historyIso, opts.historyMeta || {});
      } else {
        historyIso = null;
        if (opts.historyMode) historyMode = opts.historyMode === "list" ? "list" : "search";
        else historyMode = "search";
        showHistoryList();
      }
    }
    if (persist) {
      saveStoredView(name, name === "history" ? opts.historyIso || historyIso : null);
    }
    if (anchorId) {
      requestAnimationFrame(() => {
        const target = document.getElementById(anchorId);
        if (target) {
          target.scrollIntoView({ behavior: "smooth", block: "start" });
          return;
        }
        if (scrollTop) window.scrollTo({ top: 0, behavior: "smooth" });
      });
    } else if (scrollTop) {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }

  function jumpTo(view, anchorId = null) {
    if (!view) return;
    setView(view, { anchorId });
  }

  if (el.dock) {
    el.dock.addEventListener("click", (e) => {
      const btn = e.target.closest(".dock-item[data-view]");
      if (!btn) return;
      setView(btn.dataset.view);
    });
  }

  if (el.jumpStrip) {
    el.jumpStrip.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-jump]");
      if (!btn) return;
      jumpTo(btn.dataset.jump, btn.dataset.jumpAnchor || null);
    });
  }

  document.addEventListener("click", (e) => {
    const btn = e.target.closest(".empty-action[data-jump]");
    if (!btn) return;
    const jump = btn.dataset.jump;
    if (jump === "history-list") {
      setView("history", { scrollTop: true });
      setHistoryMode("list");
      return;
    }
    jumpTo(jump, btn.dataset.jumpAnchor || null);
  });

  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-history-mode]");
    if (!btn) return;
    setHistoryMode(btn.dataset.historyMode === "list" ? "list" : "search");
  });

  function hideMethodSheet() {
    if (!el.methodSheet) return;
    el.methodSheet.hidden = true;
    document.body.style.overflow = "";
  }

  function showMethodSheet() {
    if (!el.methodSheet) return;
    renderMethodSheet(rawData);
    el.methodSheet.hidden = false;
    document.body.style.overflow = "hidden";
  }

  function _fmtLive(key, val) {
    if (val == null || Number.isNaN(Number(val))) return "—";
    const n = Number(val);
    if (key === "mean_trust") return `${Math.round(n * 100)}٪`;
    if (key === "sample_size" || key === "conflict_n") return `${Math.round(n)}`;
    if (key.endsWith("_share")) return `${Math.round(n)}٪`;
    return `${Math.round(n * 10) / 10}`;
  }

  function _barPct(key, val) {
    if (val == null || Number.isNaN(Number(val))) return 0;
    const n = Number(val);
    if (key === "mean_trust") return Math.max(0, Math.min(100, n * 100));
    if (key === "sample_size") return Math.max(0, Math.min(100, (n / 40) * 100));
    if (key === "conflict_n") return Math.max(0, Math.min(100, (n / 20) * 100));
    return Math.max(0, Math.min(100, n));
  }

  function renderMethodSheet(data) {
    const m = (data && data.methodology) || {};
    const live = m.live || data?.tension_components || {};
    const labels = m.live_labels_fa || {};
    const score = Math.round(Number(m.score ?? data?.escalation_pct ?? 0));
    const band = m.band || data?.band || "watch";
    const bandLabel = m.band_fa || data?.band_fa || bandFa[band] || band;

    if (el.methodSheetTitle) {
      el.methodSheetTitle.textContent = m.title_fa || "چگونه شاخص تنش محاسبه می‌شود؟";
    }
    if (el.methodSheetSub) {
      el.methodSheetSub.textContent =
        m.subtitle_fa || "مقادیر محاسبه‌شده و منابع روش‌شناختی";
    }
    if (el.methodSheetKicker) {
      el.methodSheetKicker.textContent = `${m.engine || "Trust Tension Engine"} · v${m.version || "2"}`;
    }

    const metricKeys = [
      "intensity",
      "prevalence",
      "mean_tension",
      "p75_tension",
      "median_tension",
      "conflict_share",
      "hot_share",
      "mean_trust",
      "conflict_n",
      "sample_size",
    ];
    const metrics = metricKeys
      .filter((k) => live[k] != null)
      .map((k) => {
        const pctBar = _barPct(k, live[k]);
        return `
        <div class="ms-metric">
          <span>${esc(labels[k] || k)}</span>
          <strong>${esc(_fmtLive(k, live[k]))}</strong>
          <div class="ms-bar" aria-hidden="true"><i style="width:${pctBar}%"></i></div>
        </div>`;
      })
      .join("");

    const refs = (m.refs || []).map((r) => `<li>${esc(r.name || "")}</li>`).join("");

    if (el.methodSheetBody) {
      el.methodSheetBody.innerHTML = `
        <div class="ms-hero" data-band="${esc(band)}">
          <div>
            <strong>${esc(String(score))}<span style="font-size:16px;opacity:.55">/۱۰۰</span></strong>
            <span>شاخص تنش · اطمینان ${esc(
              String(data?.index_confidence ?? "—")
            )}٪</span>
          </div>
          <div class="ms-band">${esc(String(bandLabel).split("—")[0].trim())}</div>
        </div>

        <section class="ms-card">
          <h3>مقادیر این بازه</h3>
          <div class="ms-metrics">${metrics || "<p>هنوز داده کافی نیست</p>"}</div>
        </section>

        <section class="ms-card">
          <h3>منابع</h3>
          <ul class="ms-refs">${refs || "<li>—</li>"}</ul>
        </section>
      `;
    }
  }

  function hideEdgeSheet() {
    selectedEdge = null;
    if (el.edgeSheet) el.edgeSheet.hidden = true;
    if (!selectedNode && el.graphTip) el.graphTip.hidden = false;
  }

  function hideNodeSheet() {
    selectedNode = null;
    if (el.nodeSheet) el.nodeSheet.hidden = true;
    if (!selectedEdge && el.graphTip) el.graphTip.hidden = false;
  }

  function isoFromActor(node) {
    if (!node) return "";
    const code = String(node.flag_code || "").trim().toUpperCase();
    if (/^[A-Z]{2}$/.test(code) && code !== "EU") return code;
    return "";
  }

  function showNodeSheet(node) {
    selectedNode = node;
    if (!el.nodeSheet || !node) {
      hideNodeSheet();
      return;
    }
    hideEdgeSheet();
    if (el.graphTip) el.graphTip.hidden = true;
    const iso = isoFromActor(node);
    const isState = (node.kind || "state") === "state" && Boolean(iso);
    el.nodeSheetTitle.textContent = node.label || node.id || "—";
    el.nodeSheetKind.textContent = isState ? (iso || "کشور") : "بازیگر غیرکشوری";
    const bits = [];
    if (iso) bits.push(iso);
    if (node.mentions) bits.push(`${node.mentions} اشاره در بازه`);
    el.nodeSheetMeta.textContent = bits.join(" · ") || "برای فوکوس روی گراف انتخاب شد";
    if (el.nodeSheetCta) {
      el.nodeSheetCta.disabled = !isState;
      el.nodeSheetCta.textContent = isState
        ? "مشاهده تاریخ کامل"
        : "تاریخ فقط برای کشورها";
      el.nodeSheetCta.hidden = false;
    }
    el.nodeSheet.hidden = false;
  }

  function showEdgeSheet(edge) {
    selectedEdge = edge;
    if (!el.edgeSheet || !edge) {
      hideEdgeSheet();
      return;
    }
    if (el.graphTip) el.graphTip.hidden = true;
    const aFa = edge.source_fa || edge.source || "—";
    const bFa = edge.target_fa || edge.target || "—";
    const k = edge.kind || "entangled";
    const stance = edge.stance || "";
    const arrow =
      edge.directed && (k === "conflict" || stance === "negative") ? "→" : "↔";
    el.edgeSheetPair.textContent = `${aFa} ${arrow} ${bFa}`;
    el.edgeSheetKind.textContent = kindFa[k] || stanceFa[stance] || "رابطه";
    el.edgeSheetKind.dataset.kind = k;
    const bits = [];
    const newsCount = Array.isArray(edge.news) ? edge.news.length : 0;
    const idCount = Array.isArray(edge.analysis_ids) ? edge.analysis_ids.length : 0;
    const n = newsCount || idCount || edge.events || 0;
    if (n) bits.push(`${n} خبر مرتبط`);
    const power = Number(edge.strength ?? edge.match);
    if (Number.isFinite(power) && power > 0) bits.push(`قدرت ${Math.round(power)}`);
    if (edge.mode && edge.mode !== "direct") bits.push(edge.mode === "bridge" ? "پل" : "میدانی");
    el.edgeSheetMeta.textContent = bits.join(" · ");
    el.edgeSheet.hidden = false;
  }

  graph.onEdgeSelect = (edge) => {
    if (!edge) {
      hideEdgeSheet();
      return;
    }
    hideNodeSheet();
    showEdgeSheet(edge);
  };
  graph.onNodeSelect = (node) => {
    if (!node) {
      hideNodeSheet();
      return;
    }
    hideEdgeSheet();
    showNodeSheet(node);
  };
  graph.onBackgroundTap = () => {
    hideEdgeSheet();
    hideNodeSheet();
  };

  if (el.edgeSheetClose) {
    el.edgeSheetClose.addEventListener("click", () => {
      hideEdgeSheet();
      try {
        graph.clearEdgeFocus({ silent: true });
        graph.clearFocus({ silent: true });
        hideNodeSheet();
      } catch (_) {}
    });
  }

  if (el.nodeSheetClose) {
    el.nodeSheetClose.addEventListener("click", () => {
      hideNodeSheet();
      try {
        graph.clearFocus({ silent: true });
      } catch (_) {}
    });
  }

  if (el.nodeSheetCta) {
    el.nodeSheetCta.addEventListener("click", () => {
      if (!selectedNode) return;
      const iso = isoFromActor(selectedNode);
      if (!iso) return;
      openCountryHistory(iso, {
        nameFa: selectedNode.label,
        flag: selectedNode.flag,
      });
    });
  }

  if (el.methodOpen) {
    el.methodOpen.addEventListener("click", () => showMethodSheet());
  }
  if (el.methodSheetClose) {
    el.methodSheetClose.addEventListener("click", () => hideMethodSheet());
  }
  if (el.methodSheetBackdrop) {
    el.methodSheetBackdrop.addEventListener("click", () => hideMethodSheet());
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") hideMethodSheet();
  });

  if (el.edgeSheetCta) {
    el.edgeSheetCta.addEventListener("click", () => {
      if (!selectedEdge) return;
      openPairTimeline(selectedEdge);
    });
  }

  /** Curated countries always available in History tab (ISO → fa/en/flag emoji). */
  const HISTORY_SEED = [
    { iso: "IR", name_fa: "ایران", name_en: "Iran", flag: "🇮🇷" },
    { iso: "US", name_fa: "ایالات متحده آمریکا", name_en: "United States", flag: "🇺🇸" },
    { iso: "RU", name_fa: "روسیه", name_en: "Russia", flag: "🇷🇺" },
    { iso: "CN", name_fa: "چین", name_en: "China", flag: "🇨🇳" },
    { iso: "IL", name_fa: "اسرائیل", name_en: "Israel", flag: "🇮🇱" },
    { iso: "PS", name_fa: "فلسطین", name_en: "Palestine", flag: "🇵🇸" },
    { iso: "SA", name_fa: "عربستان سعودی", name_en: "Saudi Arabia", flag: "🇸🇦" },
    { iso: "TR", name_fa: "ترکیه", name_en: "Turkey", flag: "🇹🇷" },
    { iso: "IQ", name_fa: "عراق", name_en: "Iraq", flag: "🇮🇶" },
    { iso: "SY", name_fa: "سوریه", name_en: "Syria", flag: "🇸🇾" },
    { iso: "LB", name_fa: "لبنان", name_en: "Lebanon", flag: "🇱🇧" },
    { iso: "YE", name_fa: "یمن", name_en: "Yemen", flag: "🇾🇪" },
    { iso: "AF", name_fa: "افغانستان", name_en: "Afghanistan", flag: "🇦🇫" },
    { iso: "PK", name_fa: "پاکستان", name_en: "Pakistan", flag: "🇵🇰" },
    { iso: "EG", name_fa: "مصر", name_en: "Egypt", flag: "🇪🇬" },
    { iso: "AE", name_fa: "امارات", name_en: "UAE", flag: "🇦🇪" },
    { iso: "QA", name_fa: "قطر", name_en: "Qatar", flag: "🇶🇦" },
    { iso: "GB", name_fa: "بریتانیا", name_en: "United Kingdom", flag: "🇬🇧" },
    { iso: "FR", name_fa: "فرانسه", name_en: "France", flag: "🇫🇷" },
    { iso: "DE", name_fa: "آلمان", name_en: "Germany", flag: "🇩🇪" },
    { iso: "JP", name_fa: "ژاپن", name_en: "Japan", flag: "🇯🇵" },
    { iso: "IN", name_fa: "هند", name_en: "India", flag: "🇮🇳" },
    { iso: "UA", name_fa: "اوکراین", name_en: "Ukraine", flag: "🇺🇦" },
  ];

  function flagImg(code, emoji) {
    const c = String(code || "").toLowerCase();
    if (/^[a-z]{2}$/.test(c)) {
      return `<img class="flag" src="https://flagcdn.com/w40/${c}.png" alt="" loading="lazy" />`;
    }
    return `<span class="emoji-flag" aria-hidden="true">${esc(emoji || "🏳️")}</span>`;
  }

  function collectHistoryCountries() {
    const byIso = new Map();
    for (const s of HISTORY_SEED) {
      byIso.set(s.iso, { ...s, active: false });
    }
    const nodes = rawData?.graph?.nodes || [];
    for (const n of nodes) {
      if ((n.kind || "state") !== "state") continue;
      const iso = isoFromActor(n);
      if (!iso) continue;
      const prev = byIso.get(iso) || {
        iso,
        name_fa: n.label || iso,
        name_en: "",
        flag: n.flag || "",
      };
      byIso.set(iso, {
        ...prev,
        name_fa: n.label || prev.name_fa,
        flag: n.flag || prev.flag,
        active: (n.mentions || 0) > 0,
        mentions: n.mentions || 0,
      });
    }
    return [...byIso.values()].sort((a, b) => {
      if (Boolean(b.active) !== Boolean(a.active)) return b.active ? 1 : -1;
      return String(a.name_fa).localeCompare(String(b.name_fa), "fa");
    });
  }

  function showHistoryList() {
    historyIso = null;
    if (el.historyListPanel) el.historyListPanel.hidden = false;
    if (el.historyDetailPanel) el.historyDetailPanel.hidden = true;
    syncHistoryModeChrome();
    renderHistoryBrowse();
    if (historyMode === "search" && el.historySearch) {
      requestAnimationFrame(() => {
        try {
          el.historySearch.focus({ preventScroll: true });
        } catch (_) {}
      });
    }
  }

  function normalizeHistoryQuery(s) {
    return String(s || "")
      .trim()
      .toLowerCase()
      .replace(/ي/g, "ی")
      .replace(/ك/g, "ک")
      .replace(/[\u064B-\u065F\u0670]/g, "")
      .replace(/\s+/g, " ");
  }

  function historyMatchScore(row, q) {
    if (!q) return 0;
    const fa = normalizeHistoryQuery(row.name_fa);
    const en = normalizeHistoryQuery(row.name_en);
    const iso = String(row.iso || "").toLowerCase();
    if (iso === q) return 100;
    if (fa === q || en === q) return 95;
    if (fa.startsWith(q) || en.startsWith(q)) return 80;
    if (iso.startsWith(q)) return 75;
    if (fa.includes(q) || en.includes(q)) return 60;
    // token / partial: "امریکا" ≈ "آمریکا", "usa" via en
    const compact = (t) => t.replace(/[\s\-_]/g, "");
    const qc = compact(q);
    if (qc && (compact(fa).includes(qc) || compact(en).includes(qc))) return 50;
    return 0;
  }

  function syncHistoryModeChrome() {
    const mode = historyMode === "list" ? "list" : "search";
    historyMode = mode;
    for (const btn of document.querySelectorAll("[data-history-mode]")) {
      const on = btn.dataset.historyMode === mode;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    }
    if (el.historySearchWrap) el.historySearchWrap.hidden = mode === "list";
    if (el.historyBrowseSub) {
      el.historyBrowseSub.textContent =
        mode === "list"
          ? "همه کشورها · تایم‌لاین از آغاز تا امروز"
          : "کشور را پیدا کن · تایم‌لاین تاریخی";
    }
  }

  function setHistoryMode(mode) {
    historyMode = mode === "list" ? "list" : "search";
    if (historyMode === "list") historySearchQ = "";
    if (el.historySearch && historyMode === "list") el.historySearch.value = "";
    syncHistoryModeChrome();
    renderHistoryBrowse();
    if (historyMode === "search" && el.historySearch) {
      requestAnimationFrame(() => {
        try {
          el.historySearch.focus({ preventScroll: true });
        } catch (_) {}
      });
    }
  }

  function historyRowHtml(r) {
    const sub = [r.iso, r.active ? "فعال در گراف" : r.name_en].filter(Boolean).join(" · ");
    const activeCls = r.active ? " is-active" : "";
    return `<button type="button" class="history-row${activeCls}" data-history-iso="${escAttr(r.iso)}">
      ${flagImg(r.iso, r.flag)}
      <span class="meta">
        <strong>${esc(r.name_fa)}</strong>
        <span>${esc(sub)}</span>
      </span>
      <span class="chev" aria-hidden="true">‹</span>
    </button>`;
  }

  function historyChipHtml(r) {
    return `<button type="button" class="history-chip" data-history-iso="${escAttr(r.iso)}">${flagImg(r.iso, r.flag)}<span>${esc(r.name_fa)}</span></button>`;
  }

  function renderHistoryBrowse() {
    if (!el.historyList) return;
    const all = collectHistoryCountries();
    if (el.jumpHistoryMeta) {
      el.jumpHistoryMeta.textContent = `${all.length} کشور`;
    }

    // —— List mode: full directory with sections ——
    if (historyMode === "list") {
      if (el.historyChip) el.historyChip.textContent = String(all.length);
      if (!all.length) {
        el.historyList.innerHTML = emptyState({
          title: "کشوری نیست",
          hint: "بعد از لود وضعیت، کشورها اینجا می‌آیند.",
        });
        return;
      }
      const active = all.filter((r) => r.active);
      const rest = all.filter((r) => !r.active);
      const parts = [];
      if (active.length) {
        parts.push(`<div class="history-section">
          <p class="history-suggest-label">فعال در گراف · ${active.length}</p>
          ${active.map(historyRowHtml).join("")}
        </div>`);
      }
      if (rest.length) {
        parts.push(`<div class="history-section">
          <p class="history-suggest-label">سایر کشورها · ${rest.length}</p>
          ${rest.map(historyRowHtml).join("")}
        </div>`);
      }
      el.historyList.innerHTML = parts.join("");
      return;
    }

    // —— Search mode (default): suggestions / matches ——
    const q = normalizeHistoryQuery(historySearchQ);
    if (!q) {
      const active = all.filter((r) => r.active).slice(0, 10);
      const popular = HISTORY_SEED.slice(0, 8);
      if (el.historyChip) el.historyChip.textContent = String(all.length);
      const blocks = [];
      if (active.length) {
        blocks.push(`<div class="history-suggest">
          <p class="history-suggest-label">فعال در گراف</p>
          <div class="history-chips">${active.map(historyChipHtml).join("")}</div>
        </div>`);
      }
      blocks.push(`<div class="history-suggest">
        <p class="history-suggest-label">پیشنهاد سریع</p>
        <div class="history-chips">${popular.map(historyChipHtml).join("")}</div>
        <p class="history-hint">نام فارسی، انگلیسی یا کد ISO را بنویس — یا از «لیست» همه را ببین.</p>
      </div>`);
      el.historyList.innerHTML = blocks.join("");
      return;
    }

    const ranked = all
      .map((r) => ({ r, score: historyMatchScore(r, q) }))
      .filter((x) => x.score > 0)
      .sort((a, b) => b.score - a.score || String(a.r.name_fa).localeCompare(String(b.r.name_fa), "fa"))
      .slice(0, 12)
      .map((x) => x.r);

    if (el.historyChip) el.historyChip.textContent = String(ranked.length);
    if (!ranked.length) {
      el.historyList.innerHTML = emptyState({
        title: "نتیجه‌ای نبود",
        hint: "املا را عوض کن یا از تب «لیست» همه کشورها را ببین.",
        actionLabel: "نمایش لیست کامل",
        actionView: "history-list",
      });
      return;
    }
    el.historyList.innerHTML =
      `<div class="history-section">
        <p class="history-suggest-label">${ranked.length} نتیجه</p>
        ${ranked.map(historyRowHtml).join("")}
      </div>`;
  }

  // Keep old name used elsewhere
  function renderHistoryList() {
    renderHistoryBrowse();
  }

  function fmtYear(y) {
    if (y == null || y === "") return "؟";
    const n = Number(y);
    if (!Number.isFinite(n)) return String(y);
    if (n < 0) return `${Math.abs(n)} پ.م`;
    return String(n);
  }

  function fmtSpan(start, end) {
    if (start == null && end == null) return "";
    if (end == null) return `${fmtYear(start)} – اکنون`;
    return `${fmtYear(start)} – ${fmtYear(end)}`;
  }

  const POLITY_TYPE_FA = {
    empire: "امپراتوری",
    kingdom: "پادشاهی",
    emirate: "امارت",
    sultanate: "سلطنت",
    khanate: "خانات",
    caliphate: "خلافت",
    republic: "جمهوری",
    "city-state": "دولت‌شهر",
    "tribal-confederation": "اتحادیهٔ قبیله‌ای",
    "nomadic-confederation": "اتحادیهٔ کوچ‌رو",
    chiefdom: "خان‌نشین",
    theocracy: "حکومت دینی",
    principality: "شاهزاده‌نشین",
    other: "سایر",
  };
  const POLITY_MAJOR = new Set([
    "empire",
    "kingdom",
    "sultanate",
    "emirate",
    "caliphate",
    "republic",
    "khanate",
    "theocracy",
  ]);
  // Common Epoch English labels → فارسی خوانا
  const POLITY_NAME_FA = {
    "Achaemenid Empire": "هخامنشیان",
    "Sasanian Empire": "ساسانیان",
    "Parthian Empire": "اشکانیان",
    "Seleucid Empire": "سلوکیان",
    "Safavid Empire": "صفویان",
    "Qajar dynasty": "قاجاریان",
    "Qajar Iran": "قاجاریان",
    "Pahlavi dynasty": "پهلوی",
    "Pahlavi Iran": "پهلوی",
    "Afsharid dynasty": "افشاریان",
    "Afsharid Empire": "افشاریان",
    "Zand dynasty": "زندیه",
    "Zand Empire": "زندیه",
    "Islamic Republic of Iran": "جمهوری اسلامی ایران",
    "Elamite Confederation": "ایلام",
    "Neo-Elamite kingdom": "ایلام نو",
    "Middle Elamite kingdom": "ایلام میانه",
    "Median Empire": "مادها",
    "Media Atropatene": "آتروپاتن",
    "Kingdom of Persis": "پارس / فرترکه",
    "Ghaznavid Empire": "غزنویان",
    "Ghurid Sultanate": "غوریان",
    "Samanid Empire": "سامانیان",
    "Samanid dynasty": "سامانیان",
    "Buyid dynasty": "آل بویه",
    "Seljuk Empire": "سلجوقیان",
    "Khwarazmian Empire": "خوارزمشاهیان",
    "Ilkhanate": "ایلخانان",
    "Timurid Empire": "تیموریان",
    "Ottoman Empire": "امپراتوری عثمانی",
    "Umayyad Caliphate": "خلافت اموی",
    "Abbasid Caliphate": "خلافت عباسی",
    "Rashidun Caliphate": "خلافت راشدین",
    "Mongol Empire": "امپراتوری مغول",
    "Roman Empire": "امپراتوری روم",
    "Byzantine Empire": "بیزانس",
    "British Empire": "امپراتوری بریتانیا",
    "Russian Empire": "امپراتوری روسیه",
    "Soviet Union": "اتحاد جماهیر شوروی",
    "Russian SFSR": "جمهوری شوروی فدراتیو سوسیالیستی روسیه",
    "Tsardom of Russia": "تزارنشین روسیه",
    "Russian Empire": "امپراتوری روسیه",
    "Russia": "روسیه",
    "Republic of Turkey": "جمهوری ترکیه",
    "United States": "ایالات متحده آمریکا",
    "United States of America": "ایالات متحده آمریکا",
    "Kingdom of France": "پادشاهی فرانسه",
    "French Republic": "جمهوری فرانسه",
    "Kingdom of England": "پادشاهی انگلستان",
    "Kingdom of Great Britain": "بریتانیای کبیر",
    "People's Republic of China": "جمهوری خلق چین",
    "Republic of China": "جمهوری چین",
    "German Empire": "امپراتوری آلمان",
    "Nazi Germany": "آلمان نازی",
    "Weimar Republic": "جمهوری وایمار",
  };

  function polityTypeFa(type) {
    const t = String(type || "").toLowerCase();
    return POLITY_TYPE_FA[t] || "موجودیت سیاسی";
  }

  function polityDisplayName(p) {
    const fa = String(p.name_fa || "").trim();
    if (fa) return fa;
    const en = String(p.name_en || "").trim();
    if (en && POLITY_NAME_FA[en]) return POLITY_NAME_FA[en];
    return en || p.id || "—";
  }

  function tidyFaPerson(s) {
    return String(s || "")
      .replace(/\s+/g, " ")
      .replace(/رئیسجمهور/g, "رئیس‌جمهور")
      .replace(/نخستوزیر/g, "نخست‌وزیر")
      .replace(/خامنهای/g, "خامنه‌ای")
      .replace(/احمدینژاد/g, "احمدی‌نژاد")
      .replace(/روحالله/g, "روح‌الله")
      .replace(/رضاشاه/g, "رضا شاه")
      .replace(/محمدرضا\s*پهلوی/g, "محمدرضا پهلوی")
      .replace(/ناصرالدینشاه/g, "ناصرالدین‌شاه")
      .replace(/فتحعلیشاه/g, "فتحعلی‌شاه")
      .replace(/مظفرالدینشاه/g, "مظفرالدین‌شاه")
      .replace(/محمدعلیشاه/g, "محمدعلی‌شاه")
      .replace(/احمدشاه/g, "احمد شاه")
      .replace(/نادرشاه/g, "نادر شاه")
      .replace(/کریمخان/g, "کریم‌خان")
      .replace(/ابوالحسن\s*بنیصدر/g, "ابوالحسن بنی‌صدر")
      .replace(/محمدعلی\s*رجایی/g, "محمدعلی رجایی")
      .replace(/هاشمی\s*رفسنجانی/g, "هاشمی رفسنجانی")
      .trim();
  }

  function rulerRoleFa(r) {
    let role = tidyFaPerson(r.position_fa || "");
    role = role
      .replace(/\s*ایالات متحده آمریکا\s*$/u, "")
      .replace(/\s*دولت\s*ایران\s*$/u, "")
      .replace(/\s*ایران\s*$/u, "")
      .replace(/\s*آمریکا\s*$/u, "")
      .replace(/\s*دولت\s*$/u, "")
      .replace(/^Seleucid ruler$/i, "شاه سلوکی")
      .replace(/^seleucid ruler$/i, "شاه سلوکی")
      .trim();
    if (/^seleucid ruler$/i.test(String(r.position_fa || "").trim())) {
      role = "شاه سلوکی";
    }
    if (/^timurid sultan$/i.test(String(r.position_fa || "").trim())) {
      role = "سلطان تیموری";
    }
    if (/^(amir|emir)(\b|$)/i.test(String(r.position_fa || "").trim())) {
      role = role.replace(/^amir$/i, "امیر").replace(/^emir$/i, "امیر");
    }
    if (/^khan$/i.test(String(r.position_fa || "").trim())) {
      role = "خان";
    }
    return role || "حاکم";
  }

  function polityDurationYears(p) {
    const s = Number(p.start_year);
    if (!Number.isFinite(s)) return 0;
    const e = p.end_year == null ? new Date().getFullYear() : Number(p.end_year);
    if (!Number.isFinite(e)) return 0;
    return Math.max(0, e - s);
  }

  function escapeRegExp(s) {
    return String(s || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function nameHasCountryToken(name, token) {
    const n = String(name || "").toLowerCase();
    const t = String(token || "").toLowerCase().trim();
    if (!n || !t || t.length < 2) return false;
    if (n === t) return true;
    return new RegExp(`(^|[^a-z0-9])${escapeRegExp(t)}([^a-z0-9]|$)`, "i").test(n);
  }

  function isCoreCountryPolity(p, country = {}) {
    const n = String(p.name_en || "").toLowerCase();
    const fa = String(p.name_fa || "");
    const cEn = String(country.name_en || "").toLowerCase();
    const cFa = String(country.name_fa || "");
    const iso = String(country.iso || "").toUpperCase();
    if (iso === "IR" || cEn === "iran" || cFa === "ایران") {
      return (
        /\b(qajar|pahlavi)\s+iran\b/i.test(n) ||
        /islamic republic of iran/i.test(n) ||
        /^iran$/i.test(n) ||
        /ایران/.test(fa)
      );
    }
    if (iso === "US" || cEn.includes("united states")) {
      return /^(united states)\b/i.test(n) || /united states of america/i.test(n);
    }
    if (iso === "RU" || cEn === "russia" || cFa === "روسیه") {
      return (
        nameHasCountryToken(n, "russia") ||
        /soviet union|russian sfsr|russian empire|tsardom of russia/i.test(n) ||
        /روسیه|شوروی/.test(fa)
      );
    }
    if (cEn && nameHasCountryToken(n, cEn)) return true;
    if (cFa && fa && fa.includes(cFa)) return true;
    return false;
  }

  function polityKey(p) {
    return String(p.id || p.name_en || p.name_fa || "");
  }

  /** Pick readable government spans: pinned + core country + lasting majors. */
  function selectGovernmentPolities(polities, country = {}) {
    const list = Array.isArray(polities) ? polities : [];
    const candidates = list.filter((p) => {
      const type = String(p.type || "").toLowerCase();
      return p.pinned || POLITY_MAJOR.has(type);
    });

    const pinned = candidates.filter((p) => p.pinned);
    const coreOnes = candidates.filter((p) => isCoreCountryPolity(p, country));
    const openOnes = candidates.filter((p) => p.end_year == null);
    const picked = new Map();

    function add(p) {
      const key = polityKey(p);
      if (!key || picked.has(key)) return;
      picked.set(key, p);
    }

    // Rich Epoch backbone: stick to marked majors + this country's own states
    if (pinned.length >= 5) {
      pinned.forEach(add);
      coreOnes.forEach(add);
      openOnes.forEach(add);
    } else {
      pinned.forEach(add);
      coreOnes.forEach(add);
      openOnes.forEach(add);
      const hasCore = coreOnes.length > 0;
      for (const p of candidates) {
        if (picked.has(polityKey(p))) continue;
        const type = String(p.type || "").toLowerCase();
        const dur = polityDurationYears(p);
        if (hasCore) {
          if ((type === "empire" || type === "caliphate") && dur >= 120) add(p);
          continue;
        }
        if (
          dur >= 90 &&
          (type === "empire" ||
            type === "kingdom" ||
            type === "caliphate" ||
            type === "sultanate" ||
            type === "theocracy")
        ) {
          add(p);
        } else if (type === "republic" && dur >= 40) {
          add(p);
        }
      }
    }

    const rows = [...picked.values()].filter((p) => {
      // Drop flash-in-the-pan non-core states (e.g. 1-year breakaways)
      const dur = polityDurationYears(p);
      if (dur < 3 && !p.pinned && !isCoreCountryPolity(p, country) && p.end_year != null) {
        return false;
      }
      return true;
    });

    return rows.sort(
      (a, b) =>
        yearSortKey(a.start_year, a.end_year, 0) -
          yearSortKey(b.start_year, b.end_year, 0) ||
        String(a.name_en || "").localeCompare(String(b.name_en || ""))
    );
  }

  function yearRangesOverlapPositive(a0, a1, b0, b1) {
    const A0 = a0 == null ? -Infinity : Number(a0);
    const A1 = a1 == null ? Infinity : Number(a1);
    const B0 = b0 == null ? -Infinity : Number(b0);
    const B1 = b1 == null ? Infinity : Number(b1);
    const lo = Math.max(A0, B0);
    const hi = Math.min(A1, B1);
    // Inclusive years: a one-year reign (start===end) must still count
    return hi - lo >= 0;
  }

  function yearInsidePolity(year, polityStart, polityEnd) {
    const y = Number(year);
    if (!Number.isFinite(y)) return false;
    const ps = polityStart == null ? -Infinity : Number(polityStart);
    const pe = polityEnd == null ? Infinity : Number(polityEnd);
    return y >= ps && y <= pe;
  }

  function rulerFitsPolity(r, polity) {
    const start = polity.start_year;
    const end = polity.end_year;
    if (r.end_year == null) {
      return yearInsidePolity(r.start_year, start, end);
    }
    return yearRangesOverlapPositive(r.start_year, r.end_year, start, end);
  }

  function polityMatchTokens(polity) {
    const blob = `${polityDisplayName(polity)} ${polity.name_en || ""} ${polity.id || ""}`.toLowerCase();
    const tokens = [];
    const rules = [
      [/هخامن|achaemen/i, ["هخامن", "achaemen"]],
      [/ماد|median|media\b/i, ["ماد", "median"]],
      [/ایلام|elam/i, ["ایلام", "elam"]],
      [/سلوک|seleuc/i, ["سلوک", "seleuc"]],
      [/اشکان|parthia|arsacid/i, ["اشکان", "parth", "arsacid"]],
      [/ساسان|sasan/i, ["ساسان", "sasan"]],
      [/صفوی|safavid/i, ["صفوی", "safavid"]],
      [/افشار|afshar/i, ["افشار", "afshar"]],
      [/زند|zand/i, ["زند", "zand"]],
      [/قاجار|qajar/i, ["قاجار", "qajar"]],
      [/پهلوی|pahlavi/i, ["پهلوی", "pahlavi"]],
      [/سلجوق|seljuk|seljuq/i, ["سلجوق", "seljuk"]],
      [/تیمور|timurid/i, ["تیمور", "timur"]],
      [/خوارزم|khwarazm/i, ["خوارزم", "khwarazm"]],
      [/سامان|samanid/i, ["سامان", "saman"]],
      [/بویه|buyid/i, ["بویه", "buyid"]],
      [/ایلخان|ilkhan/i, ["ایلخان", "ilkhan"]],
      [/جمهوری\s*اسلامی|islamic republic/i, ["اسلامی", "خمینی", "خامن"]],
    ];
    for (const [re, toks] of rules) {
      if (re.test(blob)) tokens.push(...toks);
    }
    return tokens;
  }

  function rulerMatchBlob(r) {
    return `${r.name_fa || ""} ${r.dynasty_fa || ""} ${r.position_fa || ""}`.toLowerCase();
  }

  function dynastyScore(r, polity) {
    const tokens = polityMatchTokens(polity);
    const blob = rulerMatchBlob(r);
    let score = 0;
    for (const t of tokens) {
      if (t && blob.includes(String(t).toLowerCase())) score += 1000;
    }
    return score;
  }

  function scoreRulerPolityMatch(r, polity) {
    let score = dynastyScore(r, polity);
    // Prefer the tightest government span that still covers the ruler
    const dur = polityDurationYears(polity);
    score += Math.max(0, 800 - Math.min(dur, 800));
    // Prefer higher overlap
    const rs = Number(r.start_year);
    const re = r.end_year == null ? rs : Number(r.end_year);
    const ps = polity.start_year == null ? -Infinity : Number(polity.start_year);
    const pe = polity.end_year == null ? Infinity : Number(polity.end_year);
    if (Number.isFinite(rs)) {
      const lo = Math.max(rs, ps);
      const hi = Math.min(Number.isFinite(re) ? re : rs, pe);
      if (hi >= lo) score += Math.min(hi - lo + 1, 200);
    }
    return score;
  }

  function yearDistanceToPolity(r, polity) {
    const rs = Number(r.start_year);
    const re = r.end_year == null ? rs : Number(r.end_year);
    const ps = polity.start_year == null ? -Infinity : Number(polity.start_year);
    const pe = polity.end_year == null ? Infinity : Number(polity.end_year);
    if (!Number.isFinite(rs)) return Infinity;
    const lo = Math.max(rs, ps);
    const hi = Math.min(Number.isFinite(re) ? re : rs, pe);
    if (hi >= lo) return 0;
    // Gap between ranges
    if (Number.isFinite(re) && re < ps) return ps - re;
    if (rs > pe && Number.isFinite(pe)) return rs - pe;
    return Infinity;
  }

  /** Each ruler goes to one best-fit government (stops Elam/Medes sharing Achaemenids). */
  function assignRulersToGovernments(governments, rulers) {
    const buckets = governments.map(() => []);
    for (const r of rulers || []) {
      const dynIndexed = governments
        .map((p, i) => ({ p, i, dyn: dynastyScore(r, p) }))
        .filter((x) => x.dyn > 0);
      const hasDynastyHome = dynIndexed.length > 0;

      let candidates = [];
      if (hasDynastyHome) {
        // Dynasty-tagged rulers stay on their dynasty, never bleed into Elam/Medes/etc.
        candidates = dynIndexed
          .map((x) => ({
            i: x.i,
            score:
              scoreRulerPolityMatch(r, x.p) -
              Math.min(yearDistanceToPolity(r, x.p), 500),
          }))
          .sort((a, b) => b.score - a.score);
      } else {
        for (let i = 0; i < governments.length; i++) {
          if (!rulerFitsPolity(r, governments[i])) continue;
          candidates.push({ i, score: scoreRulerPolityMatch(r, governments[i]) });
        }
        candidates.sort((a, b) => b.score - a.score);
      }

      if (candidates.length) buckets[candidates[0].i].push(r);
    }
    for (const bucket of buckets) {
      bucket.sort(
        (a, b) =>
          yearSortKey(a.start_year, a.end_year, 0) -
          yearSortKey(b.start_year, b.end_year, 0)
      );
    }
    return buckets;
  }

  function rulersForPolity(polity, rulers) {
    // Legacy helper — prefer assignRulersToGovernments for timelines.
    return (rulers || [])
      .filter((r) => rulerFitsPolity(r, polity))
      .sort(
        (a, b) =>
          yearSortKey(a.start_year, a.end_year, 0) -
          yearSortKey(b.start_year, b.end_year, 0)
      );
  }

  function openCountryHistory(iso, meta = {}) {
    const code = String(iso || "").trim().toUpperCase();
    if (!/^[A-Z]{2}$/.test(code)) return;
    hideNodeSheet();
    hideEdgeSheet();
    setView("history", {
      scrollTop: true,
      historyIso: code,
      historyMeta: meta,
    });
  }

  function setHistoryDetailChrome(code, meta = {}) {
    const seed = HISTORY_SEED.find((s) => s.iso === code);
    const fromGraph = (rawData?.graph?.nodes || []).find((n) => isoFromActor(n) === code);
    const title = meta.nameFa || seed?.name_fa || fromGraph?.label || code;
    const flagEmoji = meta.flag || seed?.flag || fromGraph?.flag || "";
    if (el.historyDetailTitle) el.historyDetailTitle.textContent = title;
    const flagEl = document.getElementById("historyDetailFlag");
    if (flagEl) flagEl.innerHTML = flagImg(code, flagEmoji);
    return { title, seed };
  }

  async function showHistoryDetail(iso, meta = {}) {
    const code = String(iso || "").trim().toUpperCase();
    historyIso = code;
    if (el.historyListPanel) el.historyListPanel.hidden = true;
    if (el.historyDetailPanel) el.historyDetailPanel.hidden = false;
    setHistoryDetailChrome(code, meta);
    if (el.historyDetailSub) el.historyDetailSub.textContent = `${code} · در حال بارگذاری…`;
    if (el.historyDetail) {
      el.historyDetail.innerHTML = `<div class="history-loading" aria-busy="true">
        <span class="history-spinner" aria-hidden="true"></span>
        <p class="history-muted">در حال دریافت تاریخ…</p>
      </div>`;
    }

    let data = HISTORY_CACHE.get(code);
    if (!data) {
      try {
        data = await fetchCountryHistory(code);
        if (data && data.ok !== false) HISTORY_CACHE.set(code, data);
      } catch (err) {
        if (el.historyDetail) {
          el.historyDetail.innerHTML = `<div class="history-loading">
            <p class="history-muted">نتوانستیم تاریخ را بیاوریم.<br/>${esc(String(err.message || err))}</p>
            <button type="button" class="edge-sheet-cta" id="historyRetry">تلاش دوباره</button>
          </div>`;
          const retry = document.getElementById("historyRetry");
          if (retry) {
            retry.addEventListener("click", () => {
              HISTORY_CACHE.delete(code);
              showHistoryDetail(code, meta);
            });
          }
        }
        if (el.historyDetailSub) el.historyDetailSub.textContent = code;
        return;
      }
    }
    if (historyIso !== code) return; // user navigated away
    renderHistoryDetail(data);
  }

  async function fetchCountryHistory(iso) {
    const code = String(iso || "").trim().toUpperCase();
    // Static Pages first (GitHub Pages has no FastAPI), then live API for local/dev.
    const tries = [
      `./data/history/${code}.json`,
      `/api/countries/${code}/history?lang=fa&texts=1&enrich=0&dev=1`,
      `/api/countries/${code}/history?lang=fa&texts=1&enrich=0`,
    ];
    let lastErr = null;
    for (const url of tries) {
      try {
        const isApi = url.startsWith("/api/");
        const res = await fetch(url, {
          headers: isApi ? authHeaders() : {},
          cache: "no-store",
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (!data || typeof data !== "object") throw new Error("پاسخ نامعتبر");
        return data;
      } catch (err) {
        lastErr = err;
      }
    }
    throw lastErr || new Error("فایل/API تاریخ در دسترس نیست");
  }

  function yearSortKey(start, end, fallback = 0) {
    const s = Number(start);
    if (Number.isFinite(s)) return s;
    const e = Number(end);
    if (Number.isFinite(e)) return e;
    return fallback;
  }

  function rangesOverlap(a0, a1, b0, b1) {
    const A0 = a0 == null ? -Infinity : Number(a0);
    const A1 = a1 == null ? Infinity : Number(a1);
    const B0 = b0 == null ? -Infinity : Number(b0);
    const B1 = b1 == null ? Infinity : Number(b1);
    return A0 <= B1 && B0 <= A1;
  }

  const FA_YEAR_DIGITS = {
    "۰": "0",
    "۱": "1",
    "۲": "2",
    "۳": "3",
    "۴": "4",
    "۵": "5",
    "۶": "6",
    "۷": "7",
    "۸": "8",
    "۹": "9",
  };

  function toAsciiDigits(s) {
    return String(s || "").replace(/[۰-۹]/g, (ch) => FA_YEAR_DIGITS[ch] || ch);
  }

  /** Parse years from titles like «دوره مدرن اولیه (۱۵۰۱–۱۹۲۵)» or «۱۸۰۰ پ.م». */
  function parseTitleYears(title) {
    const raw = String(title || "");
    const t = toAsciiDigits(raw);
    let start = null;
    let end = null;
    const span = t.match(
      /[(\[（]\s*(-?\d{2,4})\s*[–\-−]\s*(-?\d{2,4}|اکنون|now|present)\s*[)\]）]/i
    );
    if (span) {
      start = Number(span[1]);
      const b = String(span[2]).toLowerCase();
      end = ["اکنون", "now", "present", "today"].includes(b) ? null : Number(b);
      if (raw.includes("پ.م") || /BCE|BC\b/i.test(t)) {
        if (Number.isFinite(start) && start > 0) start = -start;
        if (Number.isFinite(end) && end > 0) end = -end;
      }
      return { start, end };
    }
    const single = t.match(/(-?\d{3,4})\s*(?:پ\.?\s*م|BCE|BC\b)?/i);
    if (single && (raw.includes("پ.م") || /BCE|BC\b/i.test(t))) {
      const n = Math.abs(Number(single[1]));
      return { start: -n, end: null };
    }
    return { start: null, end: null };
  }

  // Wikipedia TOC rows that are thematic, not chronological eras
  const NON_CHRONO_PERIOD = new RegExp(
    [
      "جغرافیا",
      "نقشه",
      "بازگویی",
      "منابع",
      "پیوند",
      "جستار",
      "گاه\\s*شمار",
      "سالشمار",
      "زمینه",
      "کلیات",
      "فهرست",
      "برای مطالعه",
      "جستارهای وابسته",
      "تقسیم.?بندی",
      "خاستگاه مردم",
    ].join("|"),
    "i"
  );

  function spanFromItems(items) {
    let start = null;
    let end = null;
    for (const it of items || []) {
      const s = Number(it.start_year);
      const e = Number(it.end_year);
      if (Number.isFinite(s)) start = start == null ? s : Math.min(start, s);
      if (Number.isFinite(e)) end = end == null ? e : Math.max(end, e);
      else if (Number.isFinite(s) && it.end_year == null) end = end; // open-ended ignored for max
    }
    return { start, end };
  }

  function fillMissingYears(stops) {
    // Forward/backward fill from neighbors that have real years
    for (let i = 0; i < stops.length; i++) {
      if (stops[i].start != null || stops[i].end != null) continue;
      let prev = null;
      let next = null;
      for (let j = i - 1; j >= 0; j--) {
        if (stops[j].end != null || stops[j].start != null) {
          prev = stops[j];
          break;
        }
      }
      for (let j = i + 1; j < stops.length; j++) {
        if (stops[j].start != null || stops[j].end != null) {
          next = stops[j];
          break;
        }
      }
      if (prev && next) {
        const a = Number(prev.end ?? prev.start);
        const b = Number(next.start ?? next.end);
        if (Number.isFinite(a) && Number.isFinite(b) && a <= b) {
          stops[i].start = a;
          stops[i].end = b;
          stops[i].yearSource = "between";
        }
      } else if (prev) {
        const a = Number(prev.end ?? prev.start);
        if (Number.isFinite(a)) {
          stops[i].start = a;
          stops[i].end = null; // تا امروز / ادامه
          stops[i].yearSource = "after";
        }
      } else if (next) {
        const b = Number(next.start ?? next.end);
        if (Number.isFinite(b)) {
          stops[i].start = null;
          stops[i].end = b;
          stops[i].yearSource = "before";
        }
      }
    }
    return stops;
  }

  function formatStopYearLabel(stop) {
    if (stop.start != null || stop.end != null) {
      if (stop.yearSource === "before" && stop.start == null && stop.end != null) {
        return `تا ${fmtYear(stop.end)}`;
      }
      if (stop.yearSource === "after" && stop.end == null && stop.start != null) {
        return `${fmtYear(stop.start)} – اکنون`;
      }
      return fmtSpan(stop.start, stop.end);
    }
    return "";
  }

  /** Government spine: year range → polity → best-fit rulers/leaders. */
  function buildCountryTimeline(data) {
    const country = data.country || {};
    const rulers = data.rulers || [];
    const governments = selectGovernmentPolities(data.polities || [], country);
    const rulerBuckets = assignRulersToGovernments(governments, rulers);

    return governments.map((p, i) => {
      const start = p.start_year;
      const end = p.end_year;
      return {
        kind: "government",
        title: polityDisplayName(p),
        start,
        end,
        yearSource: "polity",
        type: polityTypeFa(p.type),
        capital: String(p.capital || "").trim(),
        sort: yearSortKey(start, end, i),
        order: i,
        rulers: rulerBuckets[i] || [],
        polity: p,
      };
    });
  }

  function isHeadRole(role) {
    return /شاهنشاه|پادشاه\s*بزرگ|شاه|پادشاه|امپراتور|رهبر|رئیس.?جمهور|سلطان|خلیفه|امیر|خان|ایلخان|ملکه|تزار|ولیعهد|amir|emir|khan/i.test(
      String(role || "")
    );
  }

  function isPmRole(role) {
    return /نخست.?وزیر|وزیر\s*اعظم|صدراعظم|prime\s*minister/i.test(String(role || ""));
  }

  function formatCapitalFa(capital) {
    const raw = String(capital || "").trim();
    if (!raw) return "";
    const map = {
      Tehran: "تهران",
      Isfahan: "اصفهان",
      Shiraz: "شیراز",
      Tabriz: "تبریز",
      Mashhad: "مشهد",
      Baghdad: "بغداد",
      Cairo: "قاهره",
      Ankara: "آنکارا",
      Istanbul: "استانبول",
      Moscow: "مسکو",
      "Washington, D.C.": "واشینگتن",
      Washington: "واشینگتن",
      London: "لندن",
      Paris: "پاریس",
      Berlin: "برلین",
      Beijing: "پکن",
      Tokyo: "توکیو",
      Susa: "شوش",
      Persepolis: "تخت جمشید",
      "Susa, Anshan": "شوش / انشان",
    };
    if (map[raw]) return map[raw];
    // Keep already-Persian / mixed labels as-is
    if (/[\u0600-\u06FF]/.test(raw)) return raw;
    return raw;
  }

  function renderRulerGroup(title, rulers) {
    if (!rulers.length) return "";
    const rows = rulers
      .map((r) => {
        const name = tidyFaPerson(r.name_fa || r.qid || "—");
        const role = rulerRoleFa(r);
        const years = fmtSpan(r.start_year, r.end_year);
        return `<li class="history-succession-item">
          <time class="hs-years">${esc(years || "—")}</time>
          <div class="hs-main">
            <strong>${esc(name)}</strong>
            <span>${esc(role)}</span>
          </div>
        </li>`;
      })
      .join("");
    return `<div class="ht-ruler-group">
      <span class="ht-related-label">${esc(title)}</span>
      <ul class="history-succession">${rows}</ul>
    </div>`;
  }

  function renderRulerList(rulers) {
    if (!rulers.length) {
      return `<p class="history-muted ht-empty-rulers">برای این بازه هنوز نام حاکمان در منبع ثبت نشده است.</p>`;
    }
    const heads = [];
    const pms = [];
    const other = [];
    for (const r of rulers) {
      const role = rulerRoleFa(r);
      if (isHeadRole(role)) heads.push(r);
      else if (isPmRole(role)) pms.push(r);
      else other.push(r);
    }
    // If classification missed everyone, show flat list
    if (!heads.length && !pms.length) {
      return renderRulerGroup("حاکمان و مقام‌ها", rulers);
    }
    return [
      renderRulerGroup("پادشاهان / رهبران / رؤسای جمهور", heads),
      renderRulerGroup("نخست‌وزیران", pms),
      renderRulerGroup("سایر مقام‌ها", other),
    ].join("");
  }

  function renderHistoryTimeline(stops) {
    if (!stops.length) {
      return `<p class="history-muted">تایم‌لاین حکومتی برای این کشور ساخته نشد.</p>`;
    }
    const lastIdx = stops.length - 1;
    const items = stops
      .map((stop, idx) => {
        const yearLabel = formatStopYearLabel(stop) || fmtSpan(stop.start, stop.end);
        const open = idx === lastIdx || stop.end == null ? " open" : "";
        const capitalFa = formatCapitalFa(stop.capital);
        const capital = capitalFa
          ? `<p class="ht-meta">پایتخت: ${esc(capitalFa)}</p>`
          : "";
        const yearsTotal = polityDurationYears({
          start_year: stop.start,
          end_year: stop.end,
        });
        const durationLine =
          yearsTotal > 0
            ? `از ${esc(fmtYear(stop.start))} تا ${esc(
                stop.end == null ? "اکنون" : fmtYear(stop.end)
              )} — مجموعاً <b>${esc(String(yearsTotal))} سال</b>`
            : `از ${esc(fmtYear(stop.start))} تا ${esc(
                stop.end == null ? "اکنون" : fmtYear(stop.end)
              )}`;
        const heads = (stop.rulers || []).filter((r) => isHeadRole(rulerRoleFa(r)));
        const rulerCount = heads.length || (stop.rulers || []).length;
        const rulerLabel =
          rulerCount > 0 ? `${rulerCount} نفر` : "بدون نام ثبت‌شده";
        return `<li class="ht-stop" data-kind="government">
          <div class="ht-axis" aria-hidden="true"><i></i></div>
          <div class="ht-card">
            <details class="history-period history-gov"${open}>
              <summary>
                <span class="ht-gov-title">
                  <span class="ht-gov-name">${esc(stop.title)}</span>
                  ${
                    yearLabel
                      ? `<span class="ht-gov-years">${esc(yearLabel)}</span>`
                      : ""
                  }
                </span>
                <span class="ht-gov-badge">${esc(stop.type || "حکومت")}</span>
              </summary>
              <p class="ht-gov-span">${durationLine}</p>
              ${capital}
              <div class="ht-related">
                <span class="ht-related-label">جزئیات حاکمان · ${esc(rulerLabel)}</span>
                ${renderRulerList(stop.rulers || [])}
              </div>
            </details>
          </div>
        </li>`;
      })
      .join("");
    return `<ol class="history-timeline">${items}</ol>`;
  }

  function renderHistoryDetail(data) {
    if (!el.historyDetail || !data) return;
    const c = data.country || {};
    const n = data.narrative || {};
    const code = c.iso || historyIso || "";
    setHistoryDetailChrome(code, { nameFa: c.name_fa || c.name_en });
    const stops = buildCountryTimeline(data);
    if (el.historyDetailSub) {
      const first = stops[0];
      const last = stops[stops.length - 1];
      const from = first ? fmtYear(first.start) : "";
      const to = last ? (last.end == null ? "اکنون" : fmtYear(last.end)) : "";
      const arc = from && to ? `${from} ← ${to}` : from || to || "";
      el.historyDetailSub.textContent = [
        "تایم‌لاین حکومتی",
        arc,
        `${stops.length} حکومت`,
      ]
        .filter(Boolean)
        .join(" · ");
    }

    const wikiLink = n.url
      ? `<a class="history-source-link" href="${escAttr(n.url)}" target="_blank" rel="noopener">ادامه در ویکی‌پدیا</a>`
      : "";

    el.historyDetail.innerHTML = `
      <div class="history-hero">
        <div class="history-stats">
          <span class="chip">${esc(String(stops.length))} حکومت</span>
          <span class="chip">از آغاز تا امروز</span>
        </div>
        ${
          n.summary
            ? `<p class="summary">${esc(n.summary)}</p>`
            : `<p class="history-muted">خلاصه روایی در دسترس نیست.</p>`
        }
        ${wikiLink}
      </div>
      <div class="history-block history-block-timeline">
        <h3>تایم‌لاین حکومتی</h3>
        <p class="history-hint">هر ردیف یک حکومت است: از این سال تا آن سال؛ جزئیات را باز کنید تا پادشاهان، رهبران یا رؤسای جمهور همان بازه را ببینید.</p>
        ${renderHistoryTimeline(stops)}
      </div>
    `;
  }

  if (el.historyList) {
    el.historyList.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-history-iso]");
      if (!btn) return;
      openCountryHistory(btn.dataset.historyIso);
    });
  }
  if (el.historyBack) {
    el.historyBack.addEventListener("click", () => {
      setView("history", { scrollTop: true, historyMode });
    });
  }
  if (el.historySearch) {
    el.historySearch.addEventListener("input", () => {
      historySearchQ = el.historySearch.value || "";
      if (historyMode !== "search") setHistoryMode("search");
      else renderHistoryBrowse();
    });
    el.historySearch.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      const q = normalizeHistoryQuery(historySearchQ);
      if (!q) return;
      const all = collectHistoryCountries();
      const best = all
        .map((r) => ({ r, score: historyMatchScore(r, q) }))
        .filter((x) => x.score > 0)
        .sort((a, b) => b.score - a.score)[0];
      if (best) openCountryHistory(best.r.iso, { nameFa: best.r.name_fa });
    });
  }

  if (el.timelineClear) {
    el.timelineClear.addEventListener("click", () => {
      timelinePairFilter = null;
      timelinePersonFilter = null;
      renderTimeline();
    });
  }

  if (el.timeline) {
    el.timeline.addEventListener("click", (e) => {
      const source = e.target.closest("a.tl-source");
      if (source) e.stopPropagation();
    });
    el.timeline.addEventListener("toggle", (e) => {
      const opened = e.target;
      if (!(opened instanceof HTMLDetailsElement) || !opened.open) return;
      if (!opened.classList.contains("timeline-item")) return;
      for (const other of el.timeline.querySelectorAll("details.timeline-item[open]")) {
        if (other !== opened) other.open = false;
      }
    }, true);
  }

  function personInitial(name) {
    const s = String(name || "").trim();
    if (!s) return "?";
    return s[0];
  }

  function readPeopleProfileCache() {
    try {
      const raw = localStorage.getItem(PEOPLE_CACHE_KEY);
      if (!raw) return {};
      const data = JSON.parse(raw);
      if (!data || typeof data !== "object" || !data.profiles) return {};
      if (Date.now() - Number(data.savedAt || 0) > PEOPLE_CACHE_TTL_MS) return {};
      return data.profiles || {};
    } catch (_) {
      return {};
    }
  }

  function writePeopleProfileCache(people) {
    try {
      const prev = readPeopleProfileCache();
      const profiles = { ...prev };
      for (const p of people || []) {
        if (!p?.id) continue;
        profiles[p.id] = {
          id: p.id,
          name_fa: p.name_fa || "",
          name_en: p.name_en || "",
          country_fa: p.country_fa || "",
          country_flag: p.country_flag || "",
          role_fa: p.role_fa || "",
          avatar_url: p.avatar_url || "",
          avatar_source: p.avatar_source || null,
          updated_at: Date.now(),
        };
      }
      localStorage.setItem(
        PEOPLE_CACHE_KEY,
        JSON.stringify({ savedAt: Date.now(), profiles })
      );
    } catch (_) {}
  }

  function mergePeopleWithCache(people) {
    const cached = readPeopleProfileCache();
    return (people || []).map((p) => {
      const c = cached[p.id];
      if (!c) return p;
      // Prefer cached avatar/role/name when live payload is empty
      return {
        ...p,
        name_fa: p.name_fa || c.name_fa,
        name_en: p.name_en || c.name_en,
        country_fa: p.country_fa || c.country_fa,
        country_flag: p.country_flag || c.country_flag,
        role_fa: p.role_fa || c.role_fa,
        avatar_url: p.avatar_url || c.avatar_url,
        avatar_source: p.avatar_source != null ? p.avatar_source : c.avatar_source,
      };
    });
  }

  async function warmAvatarCache(people) {
    if (!("caches" in window)) return;
    try {
      const cache = await caches.open(AVATAR_CACHE);
      const urls = (people || [])
        .map((p) => (p.avatar_url || "").trim())
        .filter((u) => u && (u.startsWith("http") || u.startsWith("./") || u.startsWith("/")));
      await Promise.all(
        urls.slice(0, 40).map(async (url) => {
          try {
            const hit = await cache.match(url);
            if (hit) return;
            const abs = new URL(url, window.location.href).href;
            const res = await fetch(abs, {
              mode: "cors",
              credentials: "omit",
              cache: "force-cache",
              referrerPolicy: "no-referrer",
            });
            if (res.ok) await cache.put(url, res.clone());
          } catch (_) {}
        })
      );
    } catch (_) {}
  }

  async function cachedAvatarSrc(url) {
    const u = (url || "").trim();
    if (!u || !("caches" in window)) return u;
    try {
      const cache = await caches.open(AVATAR_CACHE);
      const hit = await cache.match(u);
      if (hit) {
        const blob = await hit.blob();
        return URL.createObjectURL(blob);
      }
    } catch (_) {}
    return u;
  }

  function personAvatarHtml(p) {
    const name = p.name_fa || p.name_en || "?";
    const url = (p.avatar_url || "").trim();
    const flag = p.country_flag || "";
    const initial = `<span class="person-initial">${esc(personInitial(name))}</span>`;
    const flagHtml = flag ? `<span class="person-flag">${esc(flag)}</span>` : "";
    if (url) {
      return `<span class="person-avatar has-photo" aria-hidden="true">${initial}<img data-avatar-src="${escAttr(url)}" src="${escAttr(url)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="this.remove()" />${flagHtml}</span>`;
    }
    return `<span class="person-avatar is-generated" aria-hidden="true">${initial}${flagHtml}</span>`;
  }

  async function hydrateAvatarImages(root) {
    if (!root || !("caches" in window)) return;
    const imgs = root.querySelectorAll("img[data-avatar-src]");
    for (const img of imgs) {
      const src = img.getAttribute("data-avatar-src");
      if (!src) continue;
      const local = await cachedAvatarSrc(src);
      if (local && local !== img.src) img.src = local;
    }
  }

  function openPersonTimeline(person) {
    if (!person) return;
    const analysisIds = Array.isArray(person.analysis_ids)
      ? person.analysis_ids.map(Number).filter(Number.isFinite)
      : [];
    timelinePairFilter = null;
    timelinePersonFilter = {
      personId: person.id,
      nameFa: person.name_fa || person.name_en || person.id,
      analysisIds: [...new Set(analysisIds)],
    };
    setView("timeline");
    renderTimeline();
  }

  function collectPersonNews(filter) {
    if (!rawData || !filter) return [];
    const byId = new Map();
    const remember = (item) => {
      if (!item) return;
      const key =
        item.analysis_id != null
          ? `id:${item.analysis_id}`
          : `t:${item.ts || ""}:${item.title || ""}`;
      if (!byId.has(key)) byId.set(key, item);
    };
    const idSet = new Set(filter.analysisIds || []);
    const pools = [...(rawData.feed || []), ...(rawData.timeline || [])];
    for (const item of pools) {
      const id = item.analysis_id != null ? Number(item.analysis_id) : NaN;
      const people = item.people || [];
      if (idSet.size && idSet.has(id)) {
        remember(item);
        continue;
      }
      if (people.includes(filter.personId)) remember(item);
    }
    const list = [...byId.values()];
    list.sort((x, y) => String(x.ts || "").localeCompare(String(y.ts || "")));
    return list;
  }

  function renderPeopleList() {
    if (!el.peopleList) return;
    const people = mergePeopleWithCache([...(rawData?.people || [])]).sort(
      (a, b) => (b.mentions || 0) - (a.mentions || 0)
    );
    writePeopleProfileCache(people);
    warmAvatarCache(people);
    if (el.peopleChip) el.peopleChip.textContent = String(people.length);
    if (!people.length) {
      el.peopleList.innerHTML = emptyState({
        title: "شخصی در این بازه نیست",
        hint: "با ورود خبرهای جدید، چهره‌های مرتبط اینجا ظاهر می‌شوند.",
        actionLabel: "رفتن به تایم‌لاین خبری",
        actionView: "timeline",
      });
      return;
    }
    el.peopleList.innerHTML = people
      .map((p) => {
        const role = p.role_fa ? `<span class="person-role">${esc(p.role_fa)}</span>` : "";
        const country = [p.country_flag, p.country_fa].filter(Boolean).join(" ");
        return `
        <button type="button" class="person-row" data-person-id="${escAttr(p.id)}">
          ${personAvatarHtml(p)}
          <span class="person-meta">
            <strong class="person-name">${esc(p.name_fa || p.name_en || p.id)}</strong>
            <span class="person-sub">${esc(country || "—")}${role ? " · " + role : ""}</span>
          </span>
          <span class="person-count">${p.mentions || 0} خبر</span>
        </button>`;
      })
      .join("");
    hydrateAvatarImages(el.peopleList);
  }

  if (el.peopleList) {
    el.peopleList.addEventListener("click", (e) => {
      const row = e.target.closest(".person-row[data-person-id]");
      if (!row || !rawData?.people) return;
      const person = (rawData.people || []).find((p) => p.id === row.dataset.personId);
      if (person) openPersonTimeline(person);
    });
  }

  function openPairTimeline(edge) {
    const a = edge.source;
    const b = edge.target;
    const analysisIds = Array.isArray(edge.analysis_ids)
      ? edge.analysis_ids.map(Number).filter(Number.isFinite)
      : [];
    const news = Array.isArray(edge.news)
      ? edge.news.map((n) => ({ ...n }))
      : [];
    // If payload lost news (older cache), recover from live edge in rawData
    if (!news.length && rawData?.graph?.edges) {
      const live = (rawData.graph.edges || []).find(
        (e) =>
          (e.source === a && e.target === b) ||
          (e.source === b && e.target === a)
      );
      if (live?.news?.length) news.push(...live.news.map((n) => ({ ...n })));
      if (!analysisIds.length && live?.analysis_ids?.length) {
        analysisIds.push(
          ...live.analysis_ids.map(Number).filter(Number.isFinite)
        );
      }
    }
    timelinePersonFilter = null;
    timelinePairFilter = {
      a,
      b,
      aFa: edge.source_fa || a,
      bFa: edge.target_fa || b,
      kind: edge.kind || "",
      stance: edge.stance || "",
      analysisIds: [...new Set(analysisIds)],
      news,
    };
    hideEdgeSheet();
    setView("timeline");
    renderTimeline();
  }

  function pairEquals(a, b, x, y) {
    return (a === x && b === y) || (a === y && b === x);
  }

  function itemTouchesPair(item, a, b) {
    if (!item) return false;
    const actors = new Set(item.actors || []);
    if (actors.has(a) && actors.has(b)) return true;
    for (const r of item.relations || []) {
      if (pairEquals(a, b, r.actor_a, r.actor_b)) return true;
    }
    return false;
  }

  function collectPairNews(filter) {
    if (!rawData || !filter) return [];
    const byId = new Map();
    const remember = (item) => {
      if (!item) return;
      const key =
        item.analysis_id != null
          ? `id:${item.analysis_id}`
          : `t:${item.ts || ""}:${item.title || ""}`;
      const prev = byId.get(key);
      if (!prev) {
        byId.set(key, item);
        return;
      }
      // Prefer richer record (url / text / image / band)
      const score = (x) =>
        (x.telegram_url ? 4 : 0) +
        (x.text ? 4 : 0) +
        (x.image_url ? 3 : 0) +
        (x.band ? 2 : 0) +
        (String(x.title || "").length > 40 ? 1 : 0);
      if (score(item) > score(prev)) byId.set(key, { ...prev, ...item });
    };

    const idSet = new Set(filter.analysisIds || []);

    // 1) Authoritative news attached to the edge at build time
    for (const n of filter.news || []) remember(n);

    // 2) Resolve analysis_ids against full feed / timeline
    const pools = [...(rawData.feed || []), ...(rawData.timeline || [])];
    if (idSet.size) {
      for (const item of pools) {
        const id = item.analysis_id != null ? Number(item.analysis_id) : NaN;
        if (idSet.has(id)) remember(item);
      }
    } else {
      // No ids on edge → only items that actually mention this pair
      for (const item of pools) {
        if (itemTouchesPair(item, filter.a, filter.b)) remember(item);
      }
    }

    // 3) Synapses for this exact pair (fills gaps / older snapshots)
    const syn = (rawData.graph && rawData.graph.synapses) || [];
    for (const s of syn) {
      if (!pairEquals(filter.a, filter.b, s.a, s.b)) continue;
      const sid = s.analysis_id != null ? Number(s.analysis_id) : null;
      if (idSet.size && sid != null && !idSet.has(sid)) continue;
      remember({
        analysis_id: s.analysis_id,
        title: s.title || "بدون عنوان",
        ts: s.ts,
        telegram_url: null,
        band: null,
        item_tension: s.tension,
        actors: [s.a, s.b],
        relations: [
          {
            actor_a: filter.a,
            actor_b: filter.b,
            stance: s.stance,
            color: s.color,
            kind: s.kind,
          },
        ],
      });
    }

    // If we had ids but feed missed some, still keep edge.news stubs
    const list = [...byId.values()];
    list.sort((x, y) => String(x.ts || "").localeCompare(String(y.ts || "")));
    return list;
  }

  function renderTimeline() {
    if (!el.timeline) return;
    const pairFilter = timelinePairFilter;
    const personFilter = timelinePersonFilter;
    const filter = pairFilter || personFilter;
    let items;
    if (personFilter) {
      items = collectPersonNews(personFilter);
      if (el.timelineTitle) {
        el.timelineTitle.textContent = `تایم‌لاین · ${personFilter.nameFa}`;
      }
      if (el.timelineClear) el.timelineClear.hidden = false;
      if (el.timelineFilterBar) el.timelineFilterBar.hidden = false;
      if (el.timelineFilterLabel) {
        el.timelineFilterLabel.textContent = `خبرهای مرتبط با «${personFilter.nameFa}» — از قدیم به جدید`;
      }
      if (el.timelineFilterCount) {
        el.timelineFilterCount.textContent = `${items.length} خبر`;
      }
    } else if (pairFilter) {
      items = collectPairNews(pairFilter);
      if (el.timelineTitle) {
        el.timelineTitle.textContent = `تایم‌لاین · ${pairFilter.aFa} ↔ ${pairFilter.bFa}`;
      }
      if (el.timelineClear) el.timelineClear.hidden = false;
      if (el.timelineFilterBar) el.timelineFilterBar.hidden = false;
      if (el.timelineFilterLabel) {
        const kindLabel = kindFa[pairFilter.kind] || stanceFa[pairFilter.stance] || "رابطه";
        el.timelineFilterLabel.textContent = `خبرهایی که وضعیت «${kindLabel}» را شکل دادند — از قدیم به جدید`;
      }
      if (el.timelineFilterCount) {
        el.timelineFilterCount.textContent = `${items.length} خبر`;
      }
    } else {
      items = [...(rawData?.timeline || [])].sort((a, b) =>
        String(b.ts || "").localeCompare(String(a.ts || ""))
      );
      if (el.timelineTitle) el.timelineTitle.textContent = "تایم‌لاین";
      if (el.timelineClear) el.timelineClear.hidden = true;
      if (el.timelineFilterBar) el.timelineFilterBar.hidden = true;
    }

    if (el.timelineSub) {
      if (personFilter) {
        el.timelineSub.textContent = "فیلتر شخص فعال است — پاک کردن فیلتر همهٔ خبرها را برمی‌گرداند";
      } else if (pairFilter) {
        el.timelineSub.textContent = "فیلتر رابطه فعال است — از قدیم به جدید مرتب شده";
      } else {
        el.timelineSub.textContent =
          "خبرهای بازه را باز کن؛ از رابطه یا شخص هم می‌توانی فیلتر کنی";
      }
    }

    const emptyHtml = personFilter
      ? emptyState({
          title: "خبری برای این شخص نیست",
          hint: "در این بازه خبر مرتبطی پیدا نشد.",
          actionLabel: "دیدن همهٔ اشخاص",
          actionView: "people",
        })
      : pairFilter
        ? emptyState({
            title: "خبری برای این رابطه نیست",
            hint: "می‌توانی از نقشه رابطهٔ دیگری انتخاب کنی.",
            actionLabel: "بازگشت به نقشه",
            actionView: "graph",
          })
        : emptyState({
            title: "تایم‌لاینی نیست",
            hint: "با ورود خبرهای جدید این بخش پر می‌شود.",
            actionLabel: "دیدن وضعیت",
            actionView: "status",
          });

    el.timeline.innerHTML =
      items
        .map((t, idx) => {
          const when = t.ts ? new Date(t.ts).toLocaleString("fa-IR") : "";
          const link = t.telegram_url
            ? `<a class="tl-source" href="${escAttr(t.telegram_url)}" target="_blank" rel="noopener">منبع</a>`
            : "";
          const step = filter
            ? `<span class="tl-step">${idx + 1}</span>`
            : "";
          const fullText = timelineFullText(t);
          const thumb = t.image_url
            ? `<img class="tl-thumb" src="${escAttr(t.image_url)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="this.replaceWith(Object.assign(document.createElement('span'),{className:'tl-thumb tl-thumb-empty',ariaHidden:'true'}))" />`
            : `<span class="tl-thumb tl-thumb-empty" aria-hidden="true"></span>`;
          return `
        <details class="item timeline-item${filter ? " is-pair" : ""}">
          <summary class="tl-summary">
            <div class="tl-summary-inner">
              <div class="tl-lead">
                ${step}
                <span class="tl-thumb-wrap">${thumb}</span>
              </div>
              <div class="timeline-body">
                <h3>${esc(t.title || "بدون عنوان")}</h3>
                <div class="sub">
                  <span>${when}</span>
                  ${t.band ? `<span class="pill ${t.band}">${bandFa[t.band] || ""}</span>` : ""}
                  ${link}
                </div>
              </div>
              <span class="tl-chevron" aria-hidden="true"></span>
            </div>
          </summary>
          <div class="tl-full">
            <p>${esc(fullText).replace(/\n+/g, "<br/>")}</p>
          </div>
        </details>`;
        })
        .join("") || emptyHtml;
  }

  function renderJumpStrip(data) {
    const g = data?.graph || {};
    const edges = (g.edges || []).filter((e) => (e.mode || "direct") === "direct");
    const nodes = (g.nodes || []).filter((n) => (n.mentions || 0) > 0);
    const tl = (data?.timeline || []).length;
    const people = (data?.people || []).length;
    if (el.jumpGraphMeta) {
      el.jumpGraphMeta.textContent = `${nodes.length} کشور · ${edges.length} رابطه`;
    }
    if (el.jumpRelMeta) {
      el.jumpRelMeta.textContent = edges.length
        ? `${Math.min(12, edges.length)} رابطهٔ برتر`
        : "هنوز رابطه‌ای نیست";
    }
    if (el.jumpTlMeta) {
      el.jumpTlMeta.textContent = tl ? `${tl} خبر در تایم‌لاین` : "خبری نیست";
    }
    if (el.jumpPeopleMeta) {
      el.jumpPeopleMeta.textContent = people ? `${people} نفر` : "شخصی نیست";
    }
    if (el.jumpHistoryMeta) {
      el.jumpHistoryMeta.textContent = `${collectHistoryCountries().length} کشور`;
    }
  }

  function timelineFullText(t) {
    const text = String(t.text || "").trim();
    const summary = String(t.summary_fa || t.title || "").trim();
    const context = String(t.context_fa || "").trim();
    if (text) return text;
    if (summary && context && context !== summary) return `${summary}\n\n${context}`;
    return summary || context || "متن خبر در دسترس نیست.";
  }

  // Short plain labels: everyone should get these at a glance
  const bandFa = {
    calm: "آرام",
    watch: "تحت‌نظر",
    elevated: "تنش",
    critical: "بحرانی",
  };
  const kindFa = {
    conflict: "درگیری",
    cooperation: "همکاری",
    entangled: "دوپهلو",
    neutral: "بی‌طرف",
  };
  const stanceFa = {
    negative: "درگیری",
    positive: "همکاری",
    mixed: "دوپهلو",
    neutral: "بی‌طرف",
  };

  function flagHtml(node) {
    const code = (node.flag_code || node.flagCode || "").toLowerCase();
    // Any ISO2 code loads automatically — actors appear from news without a whitelist
    if (code && /^[a-z]{2}$/.test(code)) {
      return `<img src="https://flagcdn.com/w40/${code}.png" alt="" width="18" height="14" loading="lazy" />`;
    }
    return `<span class="emoji">${esc(node.flag || "•")}</span>`;
  }

  if (el.windows) {
    el.windows.value = windowKey;
    el.windows.addEventListener("change", () => {
      const next = String(el.windows.value || "7");
      windowKey = WINDOW_VALUES.has(next) ? next : "7";
      days = windowKey === "all" ? 0 : Number(windowKey) || 7;
      saveStoredWindow(windowKey);
      el.windows.value = windowKey;
      load();
    });
  }

  document.getElementById("kindFilters").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-kind]");
    if (!btn) return;
    kind = btn.dataset.kind;
    for (const b of btn.parentElement.querySelectorAll("button")) {
      b.classList.toggle("active", b === btn);
    }
    refreshGraph();
  });

  function syncStrengthChrome() {
    if (!el.minStrengthVal) return;
    const active = minStrength > 0;
    el.minStrengthVal.textContent = active ? `≥ ${minStrength}` : "همه";
    el.minStrengthVal.classList.toggle("is-active", active);
    if (el.strengthClear) el.strengthClear.hidden = !active;
    if (el.minStrength) {
      const min = Number(el.minStrength.min) || 0;
      const max = Number(el.minStrength.max) || 100;
      const pct = max === min ? 0 : ((minStrength - min) / (max - min)) * 100;
      el.minStrength.style.setProperty("--pct", `${pct}%`);
      el.minStrength.setAttribute("aria-valuenow", String(minStrength));
    }
  }

  function clearStrengthFilter() {
    minStrength = 0;
    if (el.minStrength) el.minStrength.value = "0";
    syncStrengthChrome();
  }

  function renderActiveFilters() {
    if (!el.activeFilters) return;
    const chips = [];
    if (kind !== "all") {
      chips.push(
        `<button type="button" class="filter-chip" data-clear="kind">${esc(
          kindFa[kind] || kind
        )}<span class="x" aria-hidden="true">×</span></button>`
      );
    }
    if (actorOff.size > 0) {
      chips.push(
        `<button type="button" class="filter-chip" data-clear="actors">${actorOff.size} کشور مخفی<span class="x" aria-hidden="true">×</span></button>`
      );
    }
    el.activeFilters.hidden = chips.length === 0;
    el.activeFilters.innerHTML = chips.join("");
  }

  el.minStrength.addEventListener("input", () => {
    minStrength = Number(el.minStrength.value);
    syncStrengthChrome();
    refreshGraph();
  });

  if (el.strengthClear) {
    el.strengthClear.addEventListener("click", () => {
      clearStrengthFilter();
      refreshGraph();
    });
  }

  if (el.activeFilters) {
    el.activeFilters.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-clear]");
      if (!btn) return;
      const what = btn.dataset.clear;
      if (what === "kind") {
        kind = "all";
        for (const b of document.querySelectorAll("#kindFilters button")) {
          b.classList.toggle("active", b.dataset.kind === "all");
        }
      } else if (what === "actors") {
        actorOff.clear();
        saveActorLayout();
      }
      refreshGraph();
    });
  }

  syncStrengthChrome();

  function authHeaders() {
    const h = {};
    const initData = tg?.initData || "";
    if (initData) h["X-Telegram-Init-Data"] = initData;
    return h;
  }

  function readSituationCache(key) {
    try {
      const raw = localStorage.getItem(SITUATION_CACHE_PREFIX + key);
      if (!raw) return null;
      const data = JSON.parse(raw);
      if (!data?.payload || Date.now() - Number(data.savedAt || 0) > SITUATION_CACHE_TTL_MS) {
        return null;
      }
      return data.payload;
    } catch (_) {
      return null;
    }
  }

  function writeSituationCache(key, payload) {
    try {
      localStorage.setItem(
        SITUATION_CACHE_PREFIX + key,
        JSON.stringify({ savedAt: Date.now(), payload })
      );
    } catch (_) {}
  }

  async function fetchSituation() {
    const fileKey = windowKey === "all" ? "all" : String(days);
    const cached = readSituationCache(fileKey);
    if (cached) {
      // Still merge people profiles from long-lived people cache
      if (Array.isArray(cached.people)) {
        cached.people = mergePeopleWithCache(cached.people);
      }
      return cached;
    }
    const tries = [
      `/api/situation?days=${days}&dev=1`,
      `/api/situation?days=${days}`,
      `./data/situation-${fileKey}.json`,
      `./data/situation-30.json`,
      `./data/situation-7.json`,
    ];
    let lastErr;
    for (const url of tries) {
      try {
        const isApi = url.startsWith("/api/");
        const res = await fetch(url, {
          headers: isApi ? authHeaders() : {},
          // Static JSON + avatars: allow browser HTTP cache; API uses server TTL
          cache: isApi ? "no-cache" : "force-cache",
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (Array.isArray(data.people)) {
          data.people = mergePeopleWithCache(data.people);
          writePeopleProfileCache(data.people);
          warmAvatarCache(data.people);
        }
        writeSituationCache(fileKey, data);
        return data;
      } catch (err) {
        lastErr = err;
      }
    }
    throw lastErr || new Error("no data");
  }

  async function fetchBriefingFallback() {
    const tries = [`/api/briefing?dev=1`, `./data/briefing.json`];
    for (const url of tries) {
      try {
        const res = await fetch(url, {
          headers: url.startsWith("/api/") ? authHeaders() : {},
          cache: "no-store",
        });
        if (!res.ok) continue;
        return await res.json();
      } catch (_) {}
    }
    return null;
  }

  async function load() {
    const restored = readStoredView();
    try {
      timelinePairFilter = null;
      timelinePersonFilter = null;
      hideEdgeSheet();
      rawData = await fetchSituation();
      if (!rawData.briefing) {
        const b = await fetchBriefingFallback();
        if (b) rawData.briefing = b;
      }
      render(rawData);
      // After data is ready, restore the tab the user was on (refresh / reopen)
      setView(restored.view, {
        scrollTop: false,
        historyIso: restored.historyIso || null,
        persist: true,
      });
    } catch (err) {
      el.band.textContent = "خطا";
      if (el.pct) el.pct.textContent = "—";
      if (el.tmStatus) el.tmStatus.dataset.band = "watch";
      if (el.graphHint) el.graphHint.textContent = String(err.message || err);
      setView(restored.view, { scrollTop: false, persist: false });
    }
  }

  // Browser back/forward or manual hash change → switch tab without full reload
  window.addEventListener("hashchange", () => {
    const restored = readStoredView();
    setView(restored.view, {
      scrollTop: true,
      historyIso: restored.historyIso || null,
      persist: true,
    });
  });

  function edgePower(e) {
    const s = Number(e?.strength);
    const m = Number(e?.match);
    const vals = [s, m].filter((v) => Number.isFinite(v));
    return vals.length ? Math.max(...vals) : 0;
  }

  function candidateActors(graphData) {
    const nodes = graphData?.nodes || [];
    const edges = graphData?.edges || [];
    const kindActive = kind !== "all";
    const strengthActive = minStrength > 0;
    if (!kindActive && !strengthActive) {
      return nodes.filter((n) => (n.mentions || 0) > 0);
    }
    const linked = new Set();
    for (const e of edges) {
      if (kindActive && e.kind !== kind) continue;
      if (strengthActive && edgePower(e) < minStrength) continue;
      linked.add(e.source);
      linked.add(e.target);
    }
    return nodes.filter((n) => linked.has(n.id));
  }

  function enabledActorSet(candidates) {
    const enabled = new Set();
    for (const n of candidates) {
      if (!actorOff.has(n.id)) enabled.add(n.id);
    }
    return enabled;
  }

  function refreshGraph() {
    if (!rawData?.graph) return;
    const candidates = candidateActors(rawData.graph);
    const enabled = enabledActorSet(candidates);
    graph.setFilters({
      kind,
      // Always an explicit allow-list so toggles + kind/strength hide flags on the map
      actors: enabled.size ? enabled : new Set(["__none__"]),
      minStrength,
    });
    graph.applyFilters();
    const stats = rawData.graph.stats || {};
    if (el.synapseChip) {
      el.synapseChip.textContent = `${stats.synapses || 0} سیناپس`;
    }
    syncStrengthChrome();
    renderActiveFilters();
    renderActorToggles(candidates);
    renderMatches(rawData);
  }

  function destroyActorSortables() {
    while (actorSortables.length) {
      const s = actorSortables.pop();
      try {
        s.destroy();
      } catch (_) {}
    }
  }

  function persistRegionOrderFromDom() {
    if (!el.actorLegend) return;
    for (const listEl of el.actorLegend.querySelectorAll(".region-list")) {
      const bucket = listEl.dataset.region;
      if (!bucket) continue;
      actorOrder[bucket] = [...listEl.querySelectorAll(".row[data-actor]")].map(
        (row) => row.dataset.actor
      );
    }
    saveActorLayout();
  }

  function renderActorToggles(candidates) {
    if (!el.actorLegend) return;
    destroyActorSortables();

    const byBucket = {};
    for (const n of candidates || []) {
      const bucket = actorBucket(n);
      (byBucket[bucket] || (byBucket[bucket] = [])).push(n);
    }

    const empty =
      kind !== "all"
        ? `در دسته «${kindFa[kind] || kind}» بازیگری نیست`
        : "هنوز بازیگری از خبرها نیست";

    const blocks = REGION_ORDER.filter((b) => (byBucket[b] || []).length)
      .map((bucket) => {
        const items = sortCandidates(byBucket[bucket], bucket);
        const rows = items
          .map((n) => {
            const on = !actorOff.has(n.id);
            return `<div class="row ${on ? "" : "off"}" data-actor="${escAttr(n.id)}">
              <span class="drag-handle" aria-hidden="true">⋮⋮</span>
              ${flagHtml(n)}
              <span class="name">${esc(n.label)}</span>
              <label class="switch" title="${on ? "نمایش در نقشه" : "مخفی از نقشه"}">
                <input type="checkbox" data-actor-toggle="${escAttr(n.id)}" ${on ? "checked" : ""} />
                <span></span>
              </label>
            </div>`;
          })
          .join("");
        return `<section class="region-block" data-region="${escAttr(bucket)}">
          <div class="region-title">${esc(REGION_FA[bucket] || bucket)}
            <span class="region-count">${items.length}</span>
          </div>
          <div class="region-list" data-region="${escAttr(bucket)}">${rows}</div>
        </section>`;
      })
      .join("");

    const total = (candidates || []).length;
    const hidden = actorOff.size;
    const wasOpen = el.actorLegend.open;
    const firstPaint = !el.actorLegend.dataset.ready;
    el.actorLegend.innerHTML = `
      <summary class="title">
        <span>نمایش کشورها · ${total}${hidden ? ` · ${hidden} مخفی` : ""}</span>
      </summary>
      <div class="actor-legend-body">
        ${blocks || `<div class="row off">${empty}</div>`}
      </div>`;
    el.actorLegend.dataset.ready = "1";
    // Keep open by default; preserve user toggle across re-renders
    el.actorLegend.open = firstPaint ? true : wasOpen;

    el.actorLegend.onchange = (e) => {
      const input = e.target.closest("input[data-actor-toggle]");
      if (!input) return;
      const id = input.dataset.actorToggle;
      if (input.checked) actorOff.delete(id);
      else actorOff.add(id);
      saveActorLayout();
      refreshGraph();
    };

    if (typeof Sortable === "undefined") return;
    for (const listEl of el.actorLegend.querySelectorAll(".region-list")) {
      actorSortables.push(
        Sortable.create(listEl, {
          animation: 150,
          // Hold / long-press then drag — works on mobile WebViews
          delay: 180,
          delayOnTouchOnly: true,
          touchStartThreshold: 4,
          handle: ".drag-handle, .name, img, .emoji",
          filter: ".switch, input",
          preventOnFilter: true,
          ghostClass: "row-ghost",
          chosenClass: "row-chosen",
          dragClass: "row-drag",
          group: { name: listEl.dataset.region, pull: false, put: false },
          onEnd: () => persistRegionOrderFromDom(),
        })
      );
    }
  }

  function renderMatches(data) {
    const g = data.graph || {};
    let edges = [...(g.edges || [])];
    if (kind !== "all") edges = edges.filter((e) => e.kind === kind);
    if (minStrength) edges = edges.filter((e) => edgePower(e) >= minStrength);
    if (actorOff.size) {
      edges = edges.filter(
        (e) => !actorOff.has(e.source) && !actorOff.has(e.target)
      );
    }
    edges = edges.slice(0, 12);

    const nodeById = Object.fromEntries((g.nodes || []).map((n) => [n.id, n]));
    const modeFa = { direct: "مستقیم", bridge: "با واسطه", field: "زمینه" };

    el.matches.innerHTML =
      edges
        .map((m, i) => {
          const a = nodeById[m.source] || { label: m.source_fa, flag_code: "" };
          const b = nodeById[m.target] || { label: m.target_fa, flag_code: "" };
          const match = Math.round(m.strength || m.match || 0);
          const relScore = Math.round(m.relation_score ?? m.score ?? 0);
          const tension = Math.round(m.tension || 0);
          const mode = modeFa[m.mode] || modeFa.direct;
          const stance = stanceFa[m.stance] || kindFa[m.kind] || "";
          return `
          <button type="button" class="match-row" data-edge-idx="${i}">
            <div class="match-row-main">
              <div class="match-pair">${flagHtml(a)} ${esc(a.label || m.source_fa)} <span style="opacity:.55">${m.directed ? "→" : "↔"}</span> ${flagHtml(b)} ${esc(b.label || m.target_fa)}</div>
              <div class="match-meta">
                <span class="pill ${m.kind || "entangled"}">${stance}</span>
                ${m.mode !== "direct" && !(m.events > 0) ? `<span>استنباطی</span>` : `<span>امتیاز ${relScore > 0 ? "+" : ""}${relScore}</span>`}
                <span>تنش ${tension}</span>
                <span>${mode}</span>
              </div>
            </div>
            <div class="match-score">
              <strong>${match}</strong>
              <div class="bar ${m.kind || ""}" data-color="${m.color || ""}"><i style="width:${Math.min(100, Math.max(absScore(relScore), match))}%"></i></div>
            </div>
            <span class="match-open">تایم‌لاین خبری</span>
          </button>`;
        })
        .join("") ||
      emptyState({
        title: "با این فیلتر رابطه‌ای نیست",
        hint: "فیلتر نقشه را روی «همه» بگذار یا آستانهٔ قدرت را کم کن.",
        actionLabel: "رفتن به نقشه",
        actionView: "graph",
      });

    el.matches.onclick = (ev) => {
      const row = ev.target.closest("[data-edge-idx]");
      if (!row) return;
      const edge = edges[Number(row.dataset.edgeIdx)];
      if (edge) openPairTimeline(edge);
    };
  }

  function absScore(n) {
    return Math.min(100, Math.abs(Number(n) || 0));
  }

  function render(data) {
    const score = Math.round(Number(data.escalation_pct ?? 0));
    const band = ["calm", "watch", "elevated", "critical"].includes(data.band)
      ? data.band
      : "watch";
    const idxConf =
      data.index_confidence != null ? Math.round(Number(data.index_confidence)) : null;
    el.band.textContent = bandFa[band] || band;
    if (el.pct) {
      el.pct.textContent = `${score}`;
      el.pct.title =
        idxConf != null
          ? `شاخص تنش ۰–۱۰۰ · اطمینان محاسبه ${idxConf}٪`
          : "شاخص تنش ۰–۱۰۰";
    }
    if (el.tmStatus) {
      el.tmStatus.dataset.band = band;
      el.tmStatus.title =
        `${data.band_fa || bandFa[band] || band} · تنش ${score}/۱۰۰`;
    }
    if (el.methodSheet && !el.methodSheet.hidden) {
      renderMethodSheet(data);
    }
    if (el.topMetrics) el.topMetrics.dataset.band = band;
    const comps = data.tension_components || {};
    const cov = data.window_coverage || {};
    const bits = [data.disclaimer_fa || data.disclaimer || ""];
    if (comps.sample_size != null || cov.sample_size != null) {
      const n = cov.sample_size ?? comps.sample_size;
      bits.push(
        `نمونه ${n}` +
          (idxConf != null ? ` · اطمینان شاخص ${idxConf}٪` : "")
      );
    }
    if (cov.partial && cov.coverage_days != null && windowKey !== "all") {
      bits.push(
        `پوشش واقعی ~${Math.round(Number(cov.coverage_days))} روز از ${cov.requested_days || days}`
      );
    } else if (windowKey === "all" && cov.coverage_days != null) {
      bits.push(`پوشش کل داده ~${Math.round(Number(cov.coverage_days))} روز`);
    }
    el.disclaimer.textContent = bits.filter(Boolean).join(" · ");

    // Mark short-history options in the window dropdown
    if (el.windows) {
      for (const opt of el.windows.options) {
        if (opt.value === "all") {
          opt.classList.remove("partial");
          opt.title = "";
          continue;
        }
        const need = Number(opt.value);
        const short =
          cov.coverage_days != null && Number(cov.coverage_days) + 0.5 < need;
        const selectedNeed = windowKey === "all" ? 0 : days;
        opt.classList.toggle("partial", short && need !== selectedNeed);
        opt.title = short
          ? `داده فقط حدود ${Math.round(Number(cov.coverage_days))} روز است`
          : "";
      }
    }

    const g = data.graph || {};

    // setData → refreshGraph owns actor chips + legend (filtered).
    graph.setData(g).then(() => refreshGraph());

    const hz = data.hormuz || {};
    el.hormuz.innerHTML = `
      <span class="pill ${hz.level || "calm"}">${bandFa[hz.level] || "—"}</span>
      <div style="margin-top:8px">${esc(hz.summary_fa || "خبری دربارهٔ هرمز نبود")}</div>
      <div class="sub" style="margin-top:6px">${hz.mentions || 0} اشاره</div>`;

    el.drivers.innerHTML = (data.drivers || [])
      .slice(0, 5)
      .map(
        (d) => `
      <div class="item">
        <h3>${esc(d.label_fa || d.id)}</h3>
        <div class="sub">
          <span class="pill ${d.level || "watch"}">${bandFa[d.level] || ""}</span>
          <span>${Math.round(d.score || 0)}</span>
        </div>
      </div>`
      )
      .join("") ||
      emptyState({
        title: "محرک فعالی نیست",
        hint: "وقتی تنش موضوعی در اخبار بالا برود اینجا دیده می‌شود.",
      });

    hideEdgeSheet();
    hideNodeSheet();
    renderJumpStrip(data);
    renderPeopleList();
    renderHistoryList();
    renderTimeline();
    renderMatches(data);

    if (data.briefing) renderBriefing(data.briefing);
    else {
      el.briefHeadline.textContent = "تحلیل روزانه هنوز آماده نیست";
      el.briefNarrative.textContent =
        "خلاصهٔ ۲۴ ساعته وقتی بریفینگ ساخته شود اینجا می‌آید. از میانبرهای پایین به نقشه و خبرها برو.";
      el.briefShifts.innerHTML = "<li>موردی ثبت نشده</li>";
      el.briefLinks.innerHTML = "<li>رابطهٔ مهمی نیست</li>";
      el.briefRisk.textContent = "";
      if (el.briefChip) el.briefChip.textContent = "—";
    }
  }

  function renderBriefing(b) {
    el.briefHeadline.textContent = b.headline_fa || "تحلیل روزانه";
    el.briefNarrative.textContent = b.narrative_fa || "";
    el.briefRisk.textContent = b.risk_outlook_fa
      ? `چشم‌انداز ریسک: ${b.risk_outlook_fa}`
      : "";
    const conf = b.confidence != null ? `${b.confidence}٪ اعتماد` : "";
    const when = b.created_at
      ? new Date(b.created_at).toLocaleString("fa-IR")
      : "";
    el.briefChip.textContent = [conf, when].filter(Boolean).join(" · ") || "۲۴س";

    el.briefShifts.innerHTML = (b.shifts_fa || [])
      .map((s) => `<li>${esc(typeof s === "string" ? s : JSON.stringify(s))}</li>`)
      .join("") || "<li>موردی ثبت نشده</li>";

    el.briefLinks.innerHTML = (b.hot_links_fa || [])
      .map((s) => {
        if (typeof s === "string") return `<li>${esc(s)}</li>`;
        return `<li><strong>${esc(s.pair || "")}</strong> — ${esc(s.why || "")}</li>`;
      })
      .join("") || "<li>رابطهٔ مهمی نیست</li>";
  }

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }
  function escAttr(s) {
    return esc(s).replace(/'/g, "&#39;");
  }

  load();
})();
