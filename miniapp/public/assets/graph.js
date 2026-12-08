(() => {
  const COLORS = {
    conflict: "#ff3b30",
    cooperation: "#34c759",
    entangled: "#ffcc00",
    neutral: "#8e8e93",
  };
  const COLOR_BY_NAME = {
    red: COLORS.conflict,
    green: COLORS.cooperation,
    yellow: COLORS.entangled,
    neutral: COLORS.neutral,
  };
  const STANCE_TO_KIND = {
    negative: "conflict",
    positive: "cooperation",
    mixed: "entangled",
    neutral: "neutral",
  };

  const COUNTRIES_GEOJSON_URL = "./data/countries-light.geojson";

  // Non-country actors: pin to real geography (never reuse a national centroid)
  const SPECIAL_ANCHORS = {
    hormuz: [26.5667, 56.25], // Strait of Hormuz narrows (water)
    nato: [50.8503, 4.3517], // Brussels HQ
    eu: [50.1, 9.2], // Central Europe (between FR/DE)
    hamas: [31.5, 34.47], // Gaza
    hezbollah: [33.85, 35.55], // S. Lebanon / Beirut area
    houthis: [15.35, 44.2], // Sana'a / N. Yemen — offset from YE centroid
  };

  const FILL = {
    idle: "rgba(120, 140, 165, 0.06)",
    active: "rgba(0, 122, 255, 0.22)",
    hover: "rgba(0, 122, 255, 0.38)",
    focus: "rgba(0, 122, 255, 0.52)",
    linked: "rgba(52, 199, 89, 0.28)",
    dim: "rgba(90, 100, 120, 0.04)",
  };
  const STROKE = {
    idle: "rgba(60, 70, 90, 0.28)",
    active: "rgba(0, 100, 220, 0.55)",
    focus: "#0071e3",
    linked: "rgba(40, 160, 70, 0.7)",
    dim: "rgba(60, 70, 90, 0.12)",
  };

  function flagUrl(code) {
    const c = (code || "").toLowerCase();
    if (/^[a-z]{2}$/.test(c)) return `https://flagcdn.com/w80/${c}.png`;
    return "";
  }

  function edgePower(e) {
    const s = Number(e?.strength);
    const m = Number(e?.match);
    const vals = [s, m].filter((v) => Number.isFinite(v));
    return vals.length ? Math.max(...vals) : 0;
  }

  function kindOf(e) {
    if (e?.kind && COLORS[e.kind]) return e.kind;
    if (e?.stance && STANCE_TO_KIND[e.stance]) return STANCE_TO_KIND[e.stance];
    if (e?.color && COLOR_BY_NAME[e.color]) {
      const entry = Object.entries(COLORS).find(([, hex]) => hex === COLOR_BY_NAME[e.color]);
      if (entry) return entry[0];
      if (e.color === "red") return "conflict";
      if (e.color === "green") return "cooperation";
      if (e.color === "yellow") return "entangled";
    }
    return "entangled";
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function hashJitter(id, slot) {
    let h = 0;
    const str = String(id || "");
    for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) >>> 0;
    const ang = ((h + slot * 97) % 360) * (Math.PI / 180);
    const r = 0.12 + (slot % 5) * 0.08;
    return { dLat: Math.sin(ang) * r, dLng: Math.cos(ang) * r };
  }

  function layoutLatLng(layoutPoint) {
    if (!layoutPoint) return null;
    let lat = Number(layoutPoint.lat);
    let lng = Number(layoutPoint.lng);
    if (!Number.isFinite(lat) || !Number.isFinite(lng)) {
      const x = Number(layoutPoint.x);
      const y = Number(layoutPoint.y);
      if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
      if (x >= 0 && x <= 1.05 && y >= 0 && y <= 1.05) {
        lng = x * 360 - 180;
        lat = 90 - y * 180;
      } else return null;
    }
    lat = Math.max(-85, Math.min(85, lat));
    lng = ((((lng + 180) % 360) + 360) % 360) - 180;
    return [lat, lng];
  }

  function applyCollisionOffsets(coordMap, pinnedIds) {
    const pinned = pinnedIds instanceof Set ? pinnedIds : new Set();
    const buckets = new Map();
    for (const [id, ll] of Object.entries(coordMap)) {
      const key = `${ll[0].toFixed(2)},${ll[1].toFixed(2)}`;
      if (!buckets.has(key)) buckets.set(key, []);
      buckets.get(key).push(id);
    }
    for (const ids of buckets.values()) {
      if (ids.length < 2) continue;
      // Keep geographic pins (Hormuz / NATO / …) fixed; nudge the others
      const movable = ids.filter((id) => !pinned.has(id));
      const anchors = ids.filter((id) => pinned.has(id));
      const start = anchors.length ? 0 : 1;
      movable.forEach((id, i) => {
        if (!anchors.length && i === 0) return;
        const j = hashJitter(id, i + start);
        const base = coordMap[id];
        coordMap[id] = [base[0] + j.dLat, base[1] + j.dLng];
      });
    }
    return coordMap;
  }

  function arcLatLngs(a, b, samples = 28) {
    const [lat1, lng1] = a;
    const [lat2, lng2] = b;
    const midLat = (lat1 + lat2) / 2;
    const midLng = (lng1 + lng2) / 2;
    const dist = Math.hypot(lat2 - lat1, lng2 - lng1);
    const bump = Math.min(18, Math.max(2, dist * 0.22));
    const dx = lng2 - lng1;
    const dy = lat2 - lat1;
    const len = Math.hypot(dx, dy) || 1;
    const cLat = midLat + (-dx / len) * bump * 0.35;
    const cLng = midLng + (dy / len) * bump * 0.35;
    const out = [];
    for (let i = 0; i <= samples; i++) {
      const t = i / samples;
      const u = 1 - t;
      out.push([
        u * u * lat1 + 2 * u * t * cLat + t * t * lat2,
        u * u * lng1 + 2 * u * t * cLng + t * t * lng2,
      ]);
    }
    return out;
  }

  function featureIso(props) {
    const raw = props?.iso_a2 || props?.ISO_A2 || props?.iso2 || props?.ISO2 || "";
    const iso = String(raw).trim().toUpperCase();
    if (!iso || iso === "-99" || iso === "NULL") return "";
    return iso;
  }

  function featureCentroid(feature) {
    const p = feature?.properties || {};
    const lat = Number(p.label_lat ?? p.LABEL_Y ?? p.label_y);
    const lng = Number(p.label_lng ?? p.LABEL_X ?? p.label_x);
    if (Number.isFinite(lat) && Number.isFinite(lng)) return [lat, lng];
    return null;
  }

  class NeuralGraph {
    constructor(container) {
      if (!window.L) {
        throw new Error("Leaflet is not loaded");
      }
      this.container =
        typeof container === "string"
          ? document.querySelector(container)
          : container;
      this.nodes = [];
      this.edges = [];
      this.allNodes = [];
      this.allEdges = [];
      this.synapses = [];
      this.layoutMap = {};
      this.filters = { kind: "all", actors: null, minStrength: 0 };
      this._focusId = null;
      this._focusEdgeId = null;
      this._laidOut = false;
      this._nodeLayer = {};
      this._edgeLayer = {};
      this._edgeHitLayer = {};
      this._coords = {};
      this._isoToNodeId = {};
      this._nodeIdToIso = {};
      this._countryLayers = {};
      this._countryCentroids = {};
      this._countriesReady = false;
      this._hoverIso = null;
      this.onEdgeSelect = null;
      this.onNodeSelect = null;
      this.onBackgroundTap = null;

      this.container.setAttribute("dir", "ltr");
      this.container.style.direction = "ltr";

      const CARTO_KEY =
        (window.TRUST_CARTO_MAP_KEY || window.TRUST_MAP_CONFIG?.cartoKey || "").trim();

      this.map = L.map(this.container, {
        zoomControl: true,
        attributionControl: true,
        worldCopyJump: false,
        minZoom: 2,
        maxZoom: 7,
        zoomSnap: 1,
        zoomDelta: 1,
        fadeAnimation: false,
      });

      const tileUrl = CARTO_KEY
        ? `https://basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}.png?key=${encodeURIComponent(CARTO_KEY)}`
        : "https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png";

      L.tileLayer(tileUrl, {
        attribution:
          '&copy; <a href="https://www.openstreetmap.org/copyright">OSM</a> &copy; <a href="https://carto.com/">CARTO</a>',
        subdomains: CARTO_KEY ? "" : "abcd",
        maxZoom: 19,
        crossOrigin: true,
      }).addTo(this.map);

      // Separate panes so country fills never steal relation clicks
      // (overlayPane=400, markerPane=600 by default)
      this.map.createPane("countriesPane");
      this.map.getPane("countriesPane").style.zIndex = 350;
      this.map.getPane("countriesPane").style.pointerEvents = "auto";
      this.map.createPane("relationsPane");
      this.map.getPane("relationsPane").style.zIndex = 450;
      this.map.getPane("relationsPane").style.pointerEvents = "auto";

      this.countryGroup = L.layerGroup({ pane: "countriesPane" }).addTo(this.map);
      this.edgeGroup = L.layerGroup({ pane: "relationsPane" }).addTo(this.map);
      this.nodeGroup = L.layerGroup().addTo(this.map);

      this.map.setView([27, 48], 3);
      this.map.on("click", () => {
        this.clearFocus();
        this.clearEdgeFocus();
        if (typeof this.onBackgroundTap === "function") this.onBackgroundTap();
      });

      window.__trustGraph = this;

      this._ro = new ResizeObserver(() => this.resize());
      this._ro.observe(this.container.parentElement || this.container);

      this._loadCountries();
    }

    async _loadCountries() {
      try {
        const res = await fetch(COUNTRIES_GEOJSON_URL, { cache: "force-cache" });
        if (!res.ok) throw new Error(`countries geojson ${res.status}`);
        const geo = await res.json();
        this._buildCountryLayer(geo);
        this._countriesReady = true;
        this._restyleCountries();
        if (this.nodes.length) this._syncMap(false);
      } catch (err) {
        console.warn("country polygons unavailable; falling back to markers", err);
        this._countriesReady = false;
      }
    }

    _buildCountryLayer(geo) {
      this.countryGroup.clearLayers();
      this._countryLayers = {};
      this._countryCentroids = {};

      this._countries = L.geoJSON(geo, {
        pane: "countriesPane",
        style: () => this._countryStyle(null, "idle"),
        onEachFeature: (feature, layer) => {
          const iso = featureIso(feature.properties);
          if (!iso) return;
          layer._iso = iso;
          this._countryLayers[iso] = layer;
          const c = featureCentroid(feature);
          if (c) this._countryCentroids[iso] = c;

          layer.on({
            mouseover: (evt) => {
              L.DomEvent.stopPropagation(evt);
              this._hoverIso = iso;
              this._paintCountry(iso);
            },
            mouseout: () => {
              if (this._hoverIso === iso) this._hoverIso = null;
              this._paintCountry(iso);
            },
            click: (evt) => {
              L.DomEvent.stopPropagation(evt);
              this._onCountryClick(iso);
            },
          });
        },
      });

      this._countries.addTo(this.countryGroup);
    }

    _countryStyle(iso, mode) {
      if (mode === "focus") {
        return {
          fillColor: FILL.focus,
          fillOpacity: 1,
          color: STROKE.focus,
          weight: 3.2,
          opacity: 1,
        };
      }
      if (mode === "linked") {
        return {
          fillColor: FILL.linked,
          fillOpacity: 1,
          color: STROKE.linked,
          weight: 1.6,
          opacity: 1,
        };
      }
      if (mode === "hover") {
        return {
          fillColor: FILL.hover,
          fillOpacity: 1,
          color: STROKE.active,
          weight: 1.8,
          opacity: 1,
        };
      }
      if (mode === "active") {
        return {
          fillColor: FILL.active,
          fillOpacity: 1,
          color: STROKE.active,
          weight: 1.2,
          opacity: 1,
        };
      }
      if (mode === "dim") {
        return {
          fillColor: FILL.dim,
          fillOpacity: 1,
          color: STROKE.dim,
          weight: 0.6,
          opacity: 1,
        };
      }
      return {
        fillColor: FILL.idle,
        fillOpacity: 1,
        color: STROKE.idle,
        weight: 0.7,
        opacity: 1,
      };
    }

    _filtersActive() {
      const f = this.filters || {};
      return (
        (f.kind && f.kind !== "all") ||
        Number(f.minStrength) > 0 ||
        f.actors instanceof Set
      );
    }

    _paintCountry(iso) {
      const layer = this._countryLayers[iso];
      if (!layer) return;
      const nodeId = this._isoToNodeId[iso];
      const keep = this._keepSets();
      const filtered = this._filtersActive();
      let mode = "idle";
      if (this._focusId || this._focusEdgeId) {
        if (nodeId && keep.nodes?.has(nodeId)) {
          mode =
            this._focusId && this._nodeIdToIso[this._focusId] === iso
              ? "focus"
              : "linked";
        } else {
          mode = "dim";
        }
      } else if (nodeId) {
        mode = "active";
      } else if (filtered) {
        // Hidden by actor / kind / strength filter
        mode = "dim";
      }
      if (this._hoverIso === iso && mode !== "focus" && nodeId) mode = "hover";
      layer.setStyle(this._countryStyle(iso, mode));
      // Only filtered-in countries stay clickable as actors
      try {
        if (layer._path) {
          layer._path.style.pointerEvents = nodeId || !filtered ? "auto" : "none";
        }
      } catch (_) {}
    }

    _restyleCountries() {
      for (const iso of Object.keys(this._countryLayers)) {
        this._paintCountry(iso);
      }
    }

    _keepSets() {
      const focusId = this._focusId;
      const focusEdgeId = this._focusEdgeId;
      let nodes = null;
      let edges = null;
      if (focusEdgeId && this._edgeLayer[focusEdgeId]) {
        const e = this.edges.find((x) => (x.id || this._edgeKey(x)) === focusEdgeId);
        nodes = new Set(e ? [e.source, e.target] : []);
        edges = new Set([focusEdgeId]);
      } else if (focusId) {
        nodes = new Set([focusId]);
        edges = new Set();
        for (const e of this.edges) {
          const eid = e.id || this._edgeKey(e);
          if (e.source === focusId || e.target === focusId) {
            nodes.add(e.source);
            nodes.add(e.target);
            edges.add(eid);
          }
        }
      }
      return { nodes, edges };
    }

    _rebuildIsoIndex() {
      this._isoToNodeId = {};
      this._nodeIdToIso = {};
      for (const n of this.nodes) {
        const iso = String(n.flag_code || "").trim().toUpperCase();
        if (!/^[A-Z]{2}$/.test(iso)) continue;
        // Prefer state actors when multiple share an ISO
        const prev = this._isoToNodeId[iso];
        if (prev) {
          const prevNode = this.nodes.find((x) => x.id === prev);
          const prevIsState = !prevNode || (prevNode.kind || "state") === "state";
          const curIsState = (n.kind || "state") === "state";
          if (prevIsState && !curIsState) continue;
        }
        this._isoToNodeId[iso] = n.id;
        this._nodeIdToIso[n.id] = iso;
      }
    }

    _onCountryClick(iso) {
      const nodeId = this._isoToNodeId[iso];
      if (!nodeId) return;
      if (this._focusId === nodeId) this.clearFocus();
      else {
        this.clearEdgeFocus({ silent: true });
        this.focusNode(nodeId);
      }
    }

    _markerHtml(n, flag, orphan) {
      const label = escapeHtml(n.label || n.title_fa || n.id);
      const kind = n.kind || "state";
      const emoji = String(n.flag || "").trim();
      const isSpecial = Boolean(SPECIAL_ANCHORS[n.id]) || kind === "theater" || kind === "nonstate";
      // Keep true 3:2 flag aspect so the full flag shows (no crop)
      const w = 28 + Math.min(10, (n.activation || n.heat || 0) / 10);
      const h = Math.round(w * (2 / 3));
      let badge;
      if (flag) {
        badge = `<img class="gm-flag" src="${escapeHtml(flag)}" alt="" width="${w}" height="${h}" loading="lazy" draggable="false" />`;
      } else if (isSpecial && emoji) {
        badge = `<span class="gm-badge" aria-hidden="true">${escapeHtml(emoji)}</span>`;
      } else {
        badge = `<span class="gm-flag gm-flag--empty" style="width:${w}px;height:${h}px"></span>`;
      }
      const orphanCls = orphan ? " is-orphan" : "";
      const specialCls = isSpecial ? " is-special" : "";
      return `<div class="gm-marker gm-marker--label${orphanCls}${specialCls}" data-id="${escapeHtml(n.id)}">${badge}<span class="gm-label">${label}</span></div>`;
    }

    _resolveCoord(n) {
      // 1) Hard geographic pins for theaters / alliances
      const special = SPECIAL_ANCHORS[n.id];
      if (special) return [...special];

      // 2) Country polygon centroid — only for real states with ISO2
      const kind = n.kind || "state";
      const isoFromIndex = this._nodeIdToIso[n.id];
      const isoRaw = String(n.flag_code || "").trim().toUpperCase();
      const iso = isoFromIndex || (/^[A-Z]{2}$/.test(isoRaw) ? isoRaw : "");
      if (kind === "state" && iso && this._countryCentroids[iso]) {
        return [...this._countryCentroids[iso]];
      }

      // 3) Server layout / node payload
      return (
        layoutLatLng(this.layoutMap[n.id]) ||
        layoutLatLng(n.layout) ||
        layoutLatLng(n.position)
      );
    }

    focusEdge(edgeId, payload) {
      this._focusEdgeId = edgeId;
      this._applyDim();
      const layer = this._edgeLayer[edgeId];
      if (layer) {
        layer.setStyle({ opacity: 1, weight: Math.max(4, (layer.options.weight || 2) + 2) });
        layer.bringToFront();
        try {
          this.map.fitBounds(layer.getBounds().pad(0.35), { animate: true, maxZoom: 5 });
        } catch (_) {}
      }
      if (typeof this.onEdgeSelect === "function") this.onEdgeSelect(payload);
    }

    clearEdgeFocus(opts = {}) {
      const had = Boolean(this._focusEdgeId);
      this._focusEdgeId = null;
      this._applyDim();
      if (!opts.silent && had && typeof this.onEdgeSelect === "function") {
        this.onEdgeSelect(null);
      }
    }

    focusNode(id) {
      this._focusId = id;
      this._applyDim();

      const iso = this._nodeIdToIso[id];
      const country = iso ? this._countryLayers[iso] : null;
      if (country) {
        try {
          this.map.fitBounds(country.getBounds().pad(0.18), {
            animate: true,
            maxZoom: 5,
            padding: [28, 28],
          });
        } catch (_) {
          this._fitLinked(id);
        }
      } else {
        this._fitLinked(id);
      }

      if (typeof this.onNodeSelect === "function") {
        const n = this.nodes.find((x) => x.id === id) || {};
        this.onNodeSelect({
          id,
          label: n.label || id,
          flag: flagUrl(n.flag_code) || n.flag || "",
          flag_code: n.flag_code || "",
          kind: n.kind || "state",
          region: n.region || n.group || "",
          mentions: n.mentions || 0,
          activation: n.activation || 0,
        });
      }
    }

    _fitLinked(id) {
      const linked = new Set([id]);
      for (const e of this.edges) {
        if (e.source === id) linked.add(e.target);
        if (e.target === id) linked.add(e.source);
      }
      const pts = [];
      for (const nid of linked) {
        const c = this._coords[nid];
        if (c) pts.push(c);
      }
      if (pts.length) {
        try {
          this.map.fitBounds(L.latLngBounds(pts).pad(0.45), {
            animate: true,
            maxZoom: 5,
            padding: [36, 36],
          });
        } catch (_) {}
      }
    }

    clearFocus(opts = {}) {
      const had = Boolean(this._focusId);
      this._focusId = null;
      this._applyDim();
      if (!opts.silent && !this._focusEdgeId) this._fitWorld();
      if (!opts.silent && had && typeof this.onNodeSelect === "function") {
        this.onNodeSelect(null);
      }
    }

    _applyDim() {
      const { nodes: keepNodes, edges: keepEdges } = this._keepSets();

      for (const [nid, marker] of Object.entries(this._nodeLayer)) {
        const el = marker.getElement?.() || marker._icon;
        if (!el) continue;
        const root = el.querySelector?.(".gm-marker") || el;
        if (!keepNodes) {
          root.classList.remove("is-dim", "is-hl");
        } else if (keepNodes.has(nid)) {
          root.classList.remove("is-dim");
          root.classList.add("is-hl");
        } else {
          root.classList.add("is-dim");
          root.classList.remove("is-hl");
        }
      }

      for (const [eid, layer] of Object.entries(this._edgeLayer)) {
        const base = layer._baseStyle || {};
        if (!keepEdges) {
          layer.setStyle({ ...base, opacity: base.opacity ?? 0.85 });
        } else if (keepEdges.has(eid)) {
          layer.setStyle({
            ...base,
            opacity: 1,
            weight: Math.max(3.5, (base.weight || 2) + (eid === this._focusEdgeId ? 2 : 0.5)),
          });
        } else {
          layer.setStyle({ ...base, opacity: 0.08 });
        }
      }

      this._restyleCountries();
    }

    _edgeKey(e) {
      return `${e.source}|${e.target}|${kindOf(e)}`;
    }

    setFilters(partial) {
      this.filters = { ...this.filters, ...partial };
    }

    async setData(graph) {
      this.allNodes = (graph.nodes || []).map((n) => ({ ...n }));
      this.allEdges = (graph.edges || []).map((e) => ({ ...e }));
      this.synapses = Array.isArray(graph.synapses) ? graph.synapses : [];
      this.layoutMap =
        graph.layout && typeof graph.layout === "object" ? { ...graph.layout } : {};
      this._laidOut = false;
      this.applyFilters({ relayout: this._hasSize() });
      this.resize();
    }

    _hasSize() {
      const w = this.container?.clientWidth || 0;
      const h = this.container?.clientHeight || 0;
      return w >= 40 && h >= 40;
    }

    applyFilters(opts = {}) {
      const { kind, actors, minStrength } = this.filters;
      const actorSet = actors instanceof Set ? actors : null;
      const kindActive = kind && kind !== "all";
      const strengthActive = Number(minStrength) > 0;
      const edgeFilterActive = kindActive || strengthActive;

      this.edges = this.allEdges.filter((e) => {
        if (kindActive && kindOf(e) !== kind && e.kind !== kind) return false;
        if (strengthActive && edgePower(e) < minStrength) return false;
        if (actorSet && actorSet.size > 0) {
          if (!actorSet.has(e.source) || !actorSet.has(e.target)) return false;
        }
        return true;
      });

      const linked = new Set();
      for (const e of this.edges) {
        linked.add(e.source);
        linked.add(e.target);
      }

      // Flags / nodes follow filters:
      // - actor toggle off → gone
      // - kind / strength on → only endpoints of surviving edges
      // - otherwise → linked or mentioned
      this.nodes = this.allNodes.filter((n) => {
        if (actorSet && actorSet.size > 0 && !actorSet.has(n.id)) return false;
        if (edgeFilterActive) return linked.has(n.id);
        return linked.has(n.id) || (n.mentions || 0) > 0;
      });

      this._rebuildIsoIndex();
      this._syncMap(Boolean(opts.relayout));
      if (this._focusId && !this.nodes.some((n) => n.id === this._focusId)) {
        this.clearFocus();
      } else if (this._focusId) {
        this.focusNode(this._focusId);
      }
    }

    _syncMap(relayout) {
      const nodeIds = new Set(this.nodes.map((n) => n.id));
      const linked = new Set();
      for (const e of this.edges) {
        linked.add(e.source);
        linked.add(e.target);
      }

      this.edgeGroup.clearLayers();
      this.nodeGroup.clearLayers();
      this._nodeLayer = {};
      this._edgeLayer = {};
      this._edgeHitLayer = {};
      this._coords = {};

      const pinned = new Set();
      for (const n of this.nodes) {
        const ll = this._resolveCoord(n);
        if (!ll) continue;
        this._coords[n.id] = ll;
        if (SPECIAL_ANCHORS[n.id] || n.kind === "theater") pinned.add(n.id);
      }
      applyCollisionOffsets(this._coords, pinned);

      // Flag on country centroid: click → select that country + highlight border
      for (const n of this.nodes) {
        const ll = this._coords[n.id];
        if (!ll) continue;
        const flag = flagUrl(n.flag_code) || "";
        const orphan = !linked.has(n.id);
        const html = this._markerHtml(n, flag, orphan);
        const icon = L.divIcon({
          className: "gm-icon",
          html,
          iconSize: [72, 52],
          iconAnchor: [36, 16],
        });
        const marker = L.marker(L.latLng(ll[0], ll[1]), {
          icon,
          keyboard: true,
          riseOnHover: true,
          interactive: true,
          bubblingMouseEvents: false,
        });
        marker.on("click", (evt) => {
          L.DomEvent.stopPropagation(evt);
          if (this._focusId === n.id) this.clearFocus();
          else {
            this.clearEdgeFocus({ silent: true });
            this.focusNode(n.id);
          }
        });
        marker.addTo(this.nodeGroup);
        this._nodeLayer[n.id] = marker;
      }

      this.edges.forEach((e, i) => {
        const id = e.id || `e:${this._edgeKey(e)}:${i}`;
        e.id = id;
        if (!nodeIds.has(e.source) || !nodeIds.has(e.target)) return;
        const a = this._coords[e.source];
        const b = this._coords[e.target];
        if (!a || !b) return;
        const kind = e.kind && COLORS[e.kind] ? e.kind : kindOf(e);
        const power = edgePower(e);
        const weight = 1.6 + Math.min(5.5, power / 18);
        const inferred = e.mode && e.mode !== "direct" && !(e.events > 0);
        const style = {
          pane: "relationsPane",
          color: COLORS[kind] || COLORS.entangled,
          weight,
          opacity: 0.85,
          dashArray: inferred ? "6 5" : null,
          lineCap: "round",
          lineJoin: "round",
          interactive: true,
          // Wider invisible hit area so thin arcs stay clickable
          className: "gm-edge",
        };
        const line = L.polyline(arcLatLngs(a, b), style);
        line._baseStyle = { ...style };
        // Invisible fat stroke underneath for easier taps (same pane, below)
        const hit = L.polyline(arcLatLngs(a, b), {
          pane: "relationsPane",
          color: "#000",
          weight: Math.max(14, weight + 10),
          opacity: 0,
          interactive: true,
          className: "gm-edge-hit",
        });
        const selectEdge = (evt) => {
          L.DomEvent.stopPropagation(evt);
          this.clearFocus({ silent: true });
          this.focusEdge(id, e);
        };
        hit.on("click", selectEdge);
        line.on("click", selectEdge);
        hit.addTo(this.edgeGroup);
        line.addTo(this.edgeGroup);
        this._edgeLayer[id] = line;
        this._edgeHitLayer[id] = hit;
      });

      this._restyleCountries();

      if (!this._hasSize()) return;
      if (relayout || !this._laidOut) {
        this._fitWorld();
        this._laidOut = true;
      }
      this._applyDim();
    }

    _fitWorld() {
      if (!this.map || !this._hasSize()) return;
      const pts = Object.values(this._coords).map((ll) => L.latLng(ll[0], ll[1]));
      if (pts.length >= 2) {
        try {
          const bounds = L.latLngBounds(pts);
          const spanLng = Math.abs(bounds.getEast() - bounds.getWest());
          const spanLat = Math.abs(bounds.getNorth() - bounds.getSouth());
          if (spanLng > 120 || spanLat > 80) {
            this.map.fitBounds(bounds.pad(0.12), {
              animate: false,
              maxZoom: 3,
              padding: [28, 28],
            });
          } else {
            this.map.fitBounds(bounds.pad(0.22), {
              animate: false,
              maxZoom: 5,
              padding: [24, 24],
            });
          }
          return;
        } catch (_) {}
      }
      this.map.setView([27, 48], 3, { animate: false });
    }

    resize() {
      if (!this.map) return;
      if (!this._hasSize()) return;
      this.map.invalidateSize({ animate: false });
      if (!this._laidOut) {
        this._syncMap(true);
        return;
      }
      if (!this._focusId && !this._focusEdgeId) this._fitWorld();
    }
  }

  window.TrustNeuralGraph = NeuralGraph;
})();
