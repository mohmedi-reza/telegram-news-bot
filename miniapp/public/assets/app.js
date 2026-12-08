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

  let days = 7;
  let rawData = null;
  const selectedActors = new Set();
  let kind = "all";
  let minStrength = 0;

  const graph = new window.TrustNeuralGraph(document.getElementById("neural"));

  const VIEW_TITLES = {
    status: "وضعیت",
    graph: "گراف",
    relations: "روابط",
    timeline: "تایم‌لاین",
  };

  const el = {
    topMetrics: document.getElementById("topMetrics"),
    tmStatus: document.getElementById("tmStatus"),
    pct: document.getElementById("pct"),
    band: document.getElementById("band"),
    matchMean: document.getElementById("matchMean"),
    graphHint: document.getElementById("graphHint"),
    synapseChip: document.getElementById("synapseChip"),
    matches: document.getElementById("matches"),
    hormuz: document.getElementById("hormuz"),
    drivers: document.getElementById("drivers"),
    timeline: document.getElementById("timeline"),
    disclaimer: document.getElementById("disclaimer"),
    briefChip: document.getElementById("briefChip"),
    briefHeadline: document.getElementById("briefHeadline"),
    briefNarrative: document.getElementById("briefNarrative"),
    briefShifts: document.getElementById("briefShifts"),
    briefLinks: document.getElementById("briefLinks"),
    briefRisk: document.getElementById("briefRisk"),
    actorFilters: document.getElementById("actorFilters"),
    actorLegend: document.getElementById("actorLegend"),
    minStrength: document.getElementById("minStrength"),
    minStrengthVal: document.getElementById("minStrengthVal"),
    viewTitle: document.getElementById("viewTitle"),
    dock: document.getElementById("dock"),
  };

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
    if (el.viewTitle) el.viewTitle.textContent = VIEW_TITLES[name] || name;
    if (name === "graph") {
      requestAnimationFrame(() => {
        try {
          graph.resize();
        } catch (_) {}
      });
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  if (el.dock) {
    el.dock.addEventListener("click", (e) => {
      const btn = e.target.closest(".dock-item[data-view]");
      if (!btn) return;
      setView(btn.dataset.view);
    });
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

  document.getElementById("windows").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-days]");
    if (!btn) return;
    days = Number(btn.dataset.days);
    for (const b of btn.parentElement.querySelectorAll("button")) {
      b.classList.toggle("active", b === btn);
    }
    load();
  });

  document.getElementById("kindFilters").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-kind]");
    if (!btn) return;
    kind = btn.dataset.kind;
    for (const b of btn.parentElement.querySelectorAll("button")) {
      b.classList.toggle("active", b === btn);
    }
    refreshGraph();
  });

  el.minStrength.addEventListener("input", () => {
    minStrength = Number(el.minStrength.value);
    el.minStrengthVal.textContent = String(minStrength);
    refreshGraph();
  });

  function authHeaders() {
    const h = {};
    const initData = tg?.initData || "";
    if (initData) h["X-Telegram-Init-Data"] = initData;
    return h;
  }

  async function fetchSituation() {
    const tries = [
      `/api/situation?days=${days}&dev=1`,
      `/api/situation?days=${days}`,
      `./data/situation-${days}.json`,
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
      rawData = await fetchSituation();
      if (!rawData.briefing) {
        const b = await fetchBriefingFallback();
        if (b) rawData.briefing = b;
      }
      render(rawData);
    } catch (err) {
      el.band.textContent = "خطا";
      if (el.tmStatus) el.tmStatus.dataset.band = "watch";
      if (el.graphHint) el.graphHint.textContent = String(err.message || err);
    }
  }

  function linkedActorIdsForCurrentKind(graphData) {
    const edges = graphData?.edges || [];
    if (kind === "all" && minStrength <= 0) return null;
    const ids = new Set();
    for (const e of edges) {
      if (kind !== "all" && e.kind !== kind) continue;
      if ((e.strength || e.match || 0) < minStrength) continue;
      ids.add(e.source);
      ids.add(e.target);
    }
    return ids;
  }

  function refreshGraph() {
    if (!rawData?.graph) return;
    // Drop actor picks that don't belong to the active stance category.
    const allowed = linkedActorIdsForCurrentKind(rawData.graph);
    if (allowed) {
      for (const id of [...selectedActors]) {
        if (!allowed.has(id)) selectedActors.delete(id);
      }
    }
    graph.setFilters({
      kind,
      actors: selectedActors.size ? new Set(selectedActors) : null,
      minStrength,
    });
    graph.applyFilters();
    const stats = rawData.graph.stats || {};
    if (el.graphHint) {
      const kindLabel = kind === "all" ? "" : ` · ${kindFa[kind] || kind}`;
      el.graphHint.textContent = `${graph.nodes.length} کشور · ${graph.edges.length} رابطه${kindLabel}`;
    }
    if (el.synapseChip) {
      el.synapseChip.textContent = `${stats.synapses || 0} سیناپس`;
    }
    // Actor chips + side legend follow the same filtered node set as the canvas.
    renderActorFiltersFromNodes(graph.nodes);
    renderLegendFromNodes(graph.nodes);
    renderMatches(rawData);
  }

  function visibleActorNodes(graphData) {
    // Prefer live filtered graph nodes; fall back to mentioned actors.
    if (graph?.nodes?.length) return [...graph.nodes];
    return (graphData.nodes || []).filter((n) => (n.mentions || 0) > 0);
  }

  function renderActorFilters(graphData) {
    renderActorFiltersFromNodes(visibleActorNodes(graphData));
  }

  function renderActorFiltersFromNodes(nodes) {
    const list = [...(nodes || [])].sort(
      (a, b) => (b.activation || 0) - (a.activation || 0)
    );
    // Drop actor selections that vanished under the current kind filter.
    for (const id of [...selectedActors]) {
      if (!list.some((n) => n.id === id)) selectedActors.delete(id);
    }
    el.actorFilters.innerHTML = list
      .map((n) => {
        const on = selectedActors.size === 0 || selectedActors.has(n.id);
        return `<button type="button" data-actor="${escAttr(n.id)}" class="${on && selectedActors.has(n.id) ? "active" : ""}">${flagHtml(n)} ${esc(n.label)}</button>`;
      })
      .join("");
    el.actorFilters.onclick = (e) => {
      const btn = e.target.closest("button[data-actor]");
      if (!btn) return;
      const id = btn.dataset.actor;
      if (selectedActors.has(id)) selectedActors.delete(id);
      else selectedActors.add(id);
      for (const b of el.actorFilters.querySelectorAll("button")) {
        b.classList.toggle("active", selectedActors.has(b.dataset.actor));
      }
      refreshGraph();
    };
  }

  function renderLegendFromNodes(nodes) {
    const list = [...(nodes || [])].sort(
      (a, b) => (b.activation || 0) - (a.activation || 0)
    );
    const rows = list
      .map((n) => {
        const dim =
          selectedActors.size > 0 && !selectedActors.has(n.id) ? "dim" : "";
        return `<div class="row ${dim}">${flagHtml(n)}<span>${esc(n.label)}</span><span class="heat">${Math.round(n.heat || 0)}</span></div>`;
      })
      .join("");
    if (el.actorLegend) {
      const empty =
        kind !== "all"
          ? `در دسته «${kindFa[kind] || kind}» بازیگری نیست`
          : "هنوز بازیگری از خبرها نیست";
      el.actorLegend.innerHTML = `<div class="title">بازیگران</div>${rows || `<div class="row dim">${empty}</div>`}`;
    }
  }

  function renderMatches(data) {
    const g = data.graph || {};
    let edges = [...(g.edges || [])];
    if (kind !== "all") edges = edges.filter((e) => e.kind === kind);
    if (minStrength) edges = edges.filter((e) => (e.strength || e.match || 0) >= minStrength);
    if (selectedActors.size) {
      edges = edges.filter(
        (e) => selectedActors.has(e.source) || selectedActors.has(e.target)
      );
    }
    edges = edges.slice(0, 12);

    const nodeById = Object.fromEntries((g.nodes || []).map((n) => [n.id, n]));
    const modeFa = { direct: "مستقیم", bridge: "با واسطه", field: "زمینه" };

    el.matches.innerHTML =
      edges
        .map((m) => {
          const a = nodeById[m.source] || { label: m.source_fa, flag_code: "" };
          const b = nodeById[m.target] || { label: m.target_fa, flag_code: "" };
          const match = Math.round(m.strength || m.match || 0);
          const relScore = Math.round(m.relation_score ?? m.score ?? 0);
          const tension = Math.round(m.tension || 0);
          const mode = modeFa[m.mode] || modeFa.direct;
          const stance = stanceFa[m.stance] || kindFa[m.kind] || "";
          return `
          <div class="match-row">
            <div>
              <div class="match-pair">${flagHtml(a)} ${esc(a.label || m.source_fa)} <span style="opacity:.55">→</span> ${flagHtml(b)} ${esc(b.label || m.target_fa)}</div>
              <div class="match-meta">
                <span class="pill ${m.kind || "entangled"}">${stance}</span>
                <span>امتیاز ${relScore > 0 ? "+" : ""}${relScore}</span>
                <span>تنش ${tension}</span>
                <span>${mode}</span>
              </div>
            </div>
            <div class="match-meta">
              <strong>${match}</strong>
              <div class="bar ${m.kind || ""}" data-color="${m.color || ""}"><i style="width:${Math.min(100, Math.max(absScore(relScore), match))}%"></i></div>
            </div>
          </div>`;
        })
        .join("") || `<div class="item">با این فیلتر رابطه‌ای نیست</div>`;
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
    el.pct.textContent = `${score}`;
    el.pct.title =
      idxConf != null
        ? `شاخص تنش ۰–۱۰۰ · اطمینان محاسبه ${idxConf}٪`
        : "شاخص تنش ۰–۱۰۰";
    el.band.textContent = bandFa[band] || band;
    if (el.tmStatus) {
      el.tmStatus.dataset.band = band;
      el.tmStatus.title = data.band_fa || bandFa[band] || band;
    }
    if (el.topMetrics) el.topMetrics.dataset.band = band;
    const comps = data.tension_components || {};
    const bits = [data.disclaimer_fa || data.disclaimer || ""];
    if (comps.sample_size != null) {
      bits.push(
        `نمونه ${comps.sample_size}` +
          (idxConf != null ? ` · اطمینان شاخص ${idxConf}٪` : "")
      );
    }
    el.disclaimer.textContent = bits.filter(Boolean).join(" · ");

    const g = data.graph || {};
    const stats = g.stats || {};
    el.matchMean.textContent =
      stats.mean_match != null ? `${Math.round(stats.mean_match)}` : "—";

    renderActorFilters(g);
    renderLegend(g);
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
      .join("") || `<div class="item">—</div>`;

    el.timeline.innerHTML = (data.timeline || [])
      .slice(0, 12)
      .map((t) => {
        const when = t.ts ? new Date(t.ts).toLocaleString("fa-IR") : "";
        const link = t.telegram_url
          ? `<a href="${escAttr(t.telegram_url)}" target="_blank" rel="noopener">منبع</a>`
          : "";
        return `
        <div class="item">
          <h3>${esc(t.title || "بدون عنوان")}</h3>
          <div class="sub">
            <span>${when}</span>
            <span class="pill ${t.band || "watch"}">${bandFa[t.band] || ""}</span>
            ${link}
          </div>
        </div>`;
      })
      .join("") || `<div class="item">تایم‌لاینی نیست</div>`;

    if (data.briefing) renderBriefing(data.briefing);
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
