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
    timelineSub: document.getElementById("timelineSub"),
    graphTip: document.querySelector(".graph-tip"),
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

  function setView(name) {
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
      requestAnimationFrame(() => {
        try {
          graph.resize();
          setTimeout(() => {
            try {
              graph.resize();
            } catch (_) {}
          }, 60);
        } catch (_) {}
      });
    }
    if (name === "timeline") renderTimeline();
    if (name === "people") renderPeopleList();
    if (name === "relations" && rawData) renderMatches(rawData);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function jumpTo(view) {
    if (!view) return;
    setView(view);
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
      jumpTo(btn.dataset.jump);
    });
  }

  document.addEventListener("click", (e) => {
    const btn = e.target.closest(".empty-action[data-jump]");
    if (!btn) return;
    jumpTo(btn.dataset.jump);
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
    if (el.graphTip) el.graphTip.hidden = false;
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
    showEdgeSheet(edge);
  };
  graph.onBackgroundTap = () => hideEdgeSheet();

  if (el.edgeSheetClose) {
    el.edgeSheetClose.addEventListener("click", () => {
      hideEdgeSheet();
      try {
        graph.clearEdgeFocus({ silent: true });
        graph.clearFocus();
      } catch (_) {}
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

  function personAvatarHtml(p) {
    const name = p.name_fa || p.name_en || "?";
    const url = (p.avatar_url || "").trim();
    const flag = p.country_flag || "";
    const initial = `<span class="person-initial">${esc(personInitial(name))}</span>`;
    const flagHtml = flag ? `<span class="person-flag">${esc(flag)}</span>` : "";
    if (url) {
      return `<span class="person-avatar has-photo" aria-hidden="true">${initial}<img src="${escAttr(url)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()" />${flagHtml}</span>`;
    }
    return `<span class="person-avatar is-generated" aria-hidden="true">${initial}${flagHtml}</span>`;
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
    const people = [...(rawData?.people || [])].sort(
      (a, b) => (b.mentions || 0) - (a.mentions || 0)
    );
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
            hint: "می‌توانی از گراف رابطهٔ دیگری انتخاب کنی.",
            actionLabel: "بازگشت به گراف",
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
    el.minStrengthVal.textContent = active ? `≥${minStrength}` : "همه";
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

  async function fetchSituation() {
    const fileKey = windowKey === "all" ? "all" : String(days);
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
        const res = await fetch(url, {
          headers: url.startsWith("/api/") ? authHeaders() : {},
          cache: "no-store",
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return await res.json();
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
    } catch (err) {
      el.band.textContent = "خطا";
      if (el.pct) el.pct.textContent = "—";
      if (el.tmStatus) el.tmStatus.dataset.band = "watch";
      if (el.graphHint) el.graphHint.textContent = String(err.message || err);
    }
  }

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
      // null = همه روشن؛ فقط وقتی چیزی خاموش است فیلتر بازیگر فعال شود
      actors:
        actorOff.size === 0
          ? null
          : enabled.size
            ? enabled
            : new Set(["__none__"]),
      minStrength,
    });
    graph.applyFilters();
    const stats = rawData.graph.stats || {};
    const allNodes = (rawData.graph.nodes || []).filter((n) => (n.mentions || 0) > 0);
    const allEdges = rawData.graph.edges || [];
    if (el.graphHint) {
      const filtered =
        kind !== "all" || minStrength > 0 || actorOff.size > 0;
      el.graphHint.textContent = filtered
        ? `${graph.nodes.length} از ${allNodes.length} کشور · ${graph.edges.length} از ${allEdges.length} رابطه`
        : `${graph.nodes.length} کشور · ${graph.edges.length} رابطه`;
    }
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
              <label class="switch" title="${on ? "نمایش در گراف" : "مخفی از گراف"}">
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

    el.actorLegend.innerHTML = `<div class="title">بازیگران</div>${
      blocks || `<div class="row off">${empty}</div>`
    }`;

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
          <button type="button" class="match-row match-row-btn" data-edge-idx="${i}">
            <div>
              <div class="match-pair">${flagHtml(a)} ${esc(a.label || m.source_fa)} <span style="opacity:.55">${m.directed ? "→" : "↔"}</span> ${flagHtml(b)} ${esc(b.label || m.target_fa)}</div>
              <div class="match-meta">
                <span class="pill ${m.kind || "entangled"}">${stance}</span>
                ${m.mode !== "direct" && !(m.events > 0) ? `<span>استنباطی</span>` : `<span>امتیاز ${relScore > 0 ? "+" : ""}${relScore}</span>`}
                <span>تنش ${tension}</span>
                <span>${mode}</span>
                <span class="match-open">تایم‌لاین خبری</span>
              </div>
            </div>
            <div class="match-meta">
              <strong>${match}</strong>
              <div class="bar ${m.kind || ""}" data-color="${m.color || ""}"><i style="width:${Math.min(100, Math.max(absScore(relScore), match))}%"></i></div>
            </div>
          </button>`;
        })
        .join("") ||
      emptyState({
        title: "با این فیلتر رابطه‌ای نیست",
        hint: "فیلتر گراف را روی «همه» بگذار یا آستانهٔ قدرت را کم کن.",
        actionLabel: "رفتن به گراف",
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
    renderJumpStrip(data);
    renderPeopleList();
    renderTimeline();
    renderMatches(data);

    if (data.briefing) renderBriefing(data.briefing);
    else {
      el.briefHeadline.textContent = "تحلیل روزانه هنوز آماده نیست";
      el.briefNarrative.textContent =
        "خلاصهٔ ۲۴ ساعته وقتی بریفینگ ساخته شود اینجا می‌آید. از میانبرهای پایین به گراف و خبرها برو.";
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
