(() => {
  const tg = window.Telegram?.WebApp;
  if (tg) {
    tg.ready();
    tg.expand();
    try {
      tg.setHeaderColor("#071018");
      tg.setBackgroundColor("#071018");
    } catch (_) {}
  }

  let days = 7;
  const graph = new window.TrustNeuralGraph(document.getElementById("neural"));

  const el = {
    pct: document.getElementById("pct"),
    band: document.getElementById("band"),
    matchMean: document.getElementById("matchMean"),
    lede: document.getElementById("lede"),
    graphHint: document.getElementById("graphHint"),
    synapseChip: document.getElementById("synapseChip"),
    matches: document.getElementById("matches"),
    actors: document.getElementById("actors"),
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
  };

  const bandFa = {
    calm: "آرام",
    watch: "تحت‌نظر",
    elevated: "بالا",
    critical: "بحرانی",
  };
  const kindFa = {
    conflict: "ستیز",
    cooperation: "همگرایی",
    entangled: "درهم‌تنیده",
  };

  document.getElementById("windows").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-days]");
    if (!btn) return;
    days = Number(btn.dataset.days);
    for (const b of btn.parentElement.querySelectorAll("button")) {
      b.classList.toggle("active", b === btn);
    }
    load();
  });

  function authHeaders() {
    const h = {};
    const initData = tg?.initData || "";
    if (initData) h["X-Telegram-Init-Data"] = initData;
    return h;
  }

  async function fetchSituation() {
    // Prefer live API (local FastAPI); fall back to static GitHub Pages JSON
    const tries = [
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

  async function load() {
    try {
      const data = await fetchSituation();
      render(data);
      if (!data.briefing) {
        fetch("./data/briefing.json", { cache: "no-store" })
          .then((r) => (r.ok ? r.json() : null))
          .then((b) => b && renderBriefing(b))
          .catch(() => {});
      }
    } catch (err) {
      el.band.textContent = "خطا";
      el.lede.textContent = String(err.message || err);
    }
  }

  function render(data) {
    const score = Math.round(Number(data.escalation_pct ?? 0));
    const band = data.band || "watch";
    el.pct.textContent = `${score}٪`;
    el.band.textContent = bandFa[band] || data.band_fa || band;
    el.disclaimer.textContent = data.disclaimer_fa || data.disclaimer || "";

    const g = data.graph || {};
    const stats = g.stats || {};
    el.matchMean.textContent =
      stats.mean_match != null ? `${Math.round(stats.mean_match)}` : "—";
    el.synapseChip.textContent = `${stats.synapses || 0} سیناپس · ${stats.edges || 0} یال`;
    el.graphHint.textContent = `${stats.nodes_active || 0} گره فعال · موتور تطبیق روی شواهد واقعی`;

    if (g.nodes) graph.setData(g);

    el.matches.innerHTML = (g.top_matches || data.relations || [])
      .slice(0, 8)
      .map((m) => {
        const a = m.a || m.a_fa || m.source_fa;
        const b = m.b || m.b_fa || m.target_fa;
        const match = Math.round(m.match || m.weight || 0);
        const kind = m.kind || "entangled";
        return `
        <div class="match-row">
          <div>
            <div class="match-pair">${esc(a)} ↔ ${esc(b)}</div>
            <div class="match-meta">
              <span class="pill ${kind}">${kindFa[kind] || kind}</span>
              <span>${m.events != null ? m.events + " رویداد" : ""}</span>
            </div>
          </div>
          <div class="match-meta">
            <strong>${match}</strong>
            <div class="bar"><i style="width:${Math.min(100, match)}%"></i></div>
          </div>
        </div>`;
      })
      .join("") || `<div class="item">هنوز پیوند کافی برای تطبیق نیست</div>`;

    el.actors.innerHTML = (data.actors || [])
      .filter((a) => (a.mentions || 0) > 0)
      .slice(0, 8)
      .map(
        (a) => `
      <div class="actor">
        <div>
          <strong>${esc(a.name_fa || a.title_fa || a.id)}</strong>
          <div class="sub">${a.mentions || 0} اشاره</div>
        </div>
        <span class="pill ${a.level || "watch"}">${bandFa[a.level] || ""}</span>
        <strong>${Math.round(a.heat || a.score || 0)}</strong>
      </div>`
      )
      .join("") || `<div class="item">دادهٔ بازیگر نیست</div>`;

    const hz = data.hormuz || {};
    el.hormuz.innerHTML = `
      <span class="pill ${hz.level || "calm"}">${bandFa[hz.level] || "—"}</span>
      <div style="margin-top:8px">${esc(hz.summary_fa || "بدون اشارهٔ معنادار")}</div>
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
      .slice(0, 16)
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
        const pair = s.pair || s.link || "";
        const why = s.why || s.reason || "";
        return `<li><strong>${esc(pair)}</strong> — ${esc(why)}</li>`;
      })
      .join("") || "<li>پیوند داغی نیست</li>";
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
