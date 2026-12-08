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

  class NeuralGraph {
    constructor(container) {
      if (!window.cytoscape) {
        throw new Error("Cytoscape.js is not loaded");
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
      this.filters = { kind: "all", actors: null, minStrength: 0 };
      this._focusId = null;
      this._focusEdgeId = null;
      this._laidOut = false;
      this.onEdgeSelect = null;
      this.onBackgroundTap = null;
      this.cy = cytoscape({
        container: this.container,
        elements: [],
        minZoom: 0.35,
        maxZoom: 2.8,
        wheelSensitivity: 0.25,
        boxSelectionEnabled: false,
        autoungrabify: false,
        style: this._stylesheet(),
        layout: { name: "preset" },
      });
      this._bindInteractions();
      this._ro = new ResizeObserver(() => this.resize());
      this._ro.observe(this.container.parentElement || this.container);
    }

    _stylesheet() {
      return [
        {
          selector: "node",
          style: {
            label: "data(label)",
            "font-family": "Vazirmatn, Tahoma, sans-serif",
            "font-size": 10,
            "font-weight": 600,
            color: "#1c1c1e",
            "text-valign": "bottom",
            "text-halign": "center",
            "text-margin-y": 6,
            "text-max-width": 72,
            "text-wrap": "wrap",
            "text-outline-width": 3,
            "text-outline-color": "#ffffff",
            "text-outline-opacity": 0.95,
            width: "data(size)",
            height: "data(size)",
            "background-color": "#dfe3ea",
            "background-fit": "cover",
            "background-clip": "node",
            "border-width": 2,
            "border-color": "#ffffff",
            "overlay-padding": 4,
            "z-index": 10,
          },
        },
        {
          selector: "node[flag]",
          style: {
            "background-image": "data(flag)",
            "background-image-opacity": 1,
          },
        },
        {
          selector: "node.dim",
          style: {
            opacity: 0.18,
            "z-index": 1,
          },
        },
        {
          selector: "node.hl",
          style: {
            "border-width": 3,
            "border-color": "#007aff",
            "z-index": 20,
          },
        },
        {
          selector: "node.orphan",
          style: {
            opacity: 0.72,
            "border-style": "dashed",
            "border-width": 2,
            "border-color": "#aeaeb2",
          },
        },
        {
          selector: "edge",
          style: {
            width: "data(width)",
            "curve-style": "bezier",
            "line-color": "data(color)",
            "target-arrow-color": "data(color)",
            "target-arrow-shape": "data(arrow)",
            "arrow-scale": 0.85,
            opacity: 0.88,
            "line-cap": "round",
            "line-style": "data(lineStyle)",
            "z-index": 5,
          },
        },
        {
          selector: "edge.dim",
          style: {
            opacity: 0.08,
            "z-index": 1,
          },
        },
        {
          selector: "edge.hl",
          style: {
            opacity: 1,
            width: "mapData(width, 1, 8, 2.5, 9)",
            "z-index": 15,
          },
        },
        {
          selector: "edge.edge-sel",
          style: {
            opacity: 1,
            width: "mapData(width, 1, 8, 3.2, 11)",
            "line-style": "solid",
            "z-index": 25,
          },
        },
        {
          selector: "core",
          style: {
            "active-bg-size": 0,
          },
        },
      ];
    }

    _bindInteractions() {
      const cy = this.cy;
      cy.on("tap", "node", (evt) => {
        this.clearEdgeFocus({ silent: true });
        const id = evt.target.id();
        if (this._focusId === id) {
          this.clearFocus();
        } else {
          this.focusNode(id);
        }
      });
      cy.on("tap", "edge", (evt) => {
        evt.stopPropagation();
        const edgeEl = evt.target;
        const payload = edgeEl.data("payload") || null;
        if (!payload) return;
        this.clearFocus({ silent: true });
        this.focusEdge(edgeEl.id(), payload);
      });
      cy.on("tap", (evt) => {
        if (evt.target === cy) {
          this.clearFocus();
          this.clearEdgeFocus();
          if (typeof this.onBackgroundTap === "function") this.onBackgroundTap();
        }
      });
      cy.on("mouseover", "node", (evt) => {
        const container = this.container;
        if (container) container.title = evt.target.data("label") || "";
      });
      cy.on("mouseout", "node", () => {
        if (this.container) this.container.title = "";
      });
      cy.on("mouseover", "edge", (evt) => {
        const payload = evt.target.data("payload");
        if (!payload || !this.container) return;
        const a = payload.source_fa || payload.source || "";
        const b = payload.target_fa || payload.target || "";
        this.container.title = a && b ? `${a} ↔ ${b}` : "";
      });
      cy.on("mouseout", "edge", () => {
        if (this.container) this.container.title = "";
      });
    }

    focusEdge(edgeId, payload) {
      this._focusEdgeId = edgeId;
      const cy = this.cy;
      const edge = cy.getElementById(edgeId);
      if (!edge || edge.empty()) return;
      const neighborhood = edge.connectedNodes().union(edge);
      cy.batch(() => {
        cy.elements().addClass("dim").removeClass("hl").removeClass("edge-sel");
        neighborhood.removeClass("dim").addClass("hl");
        edge.addClass("edge-sel");
      });
      if (typeof this.onEdgeSelect === "function") {
        this.onEdgeSelect(payload);
      }
    }

    clearEdgeFocus(opts = {}) {
      const had = Boolean(this._focusEdgeId);
      this._focusEdgeId = null;
      this.cy.edges().removeClass("edge-sel");
      if (!opts.silent && had && typeof this.onEdgeSelect === "function") {
        this.onEdgeSelect(null);
      }
    }

    focusNode(id) {
      this._focusId = id;
      const cy = this.cy;
      const node = cy.getElementById(id);
      if (!node || node.empty()) return;
      const neighborhood = node.closedNeighborhood();
      cy.batch(() => {
        cy.elements().addClass("dim").removeClass("hl").removeClass("edge-sel");
        neighborhood.removeClass("dim").addClass("hl");
      });
      cy.animate(
        {
          fit: { eles: neighborhood, padding: 48 },
        },
        { duration: 280 }
      );
    }

    clearFocus(opts = {}) {
      this._focusId = null;
      if (!opts.silent) {
        this.cy.elements().removeClass("dim").removeClass("hl");
        if (!this._focusEdgeId) {
          this.cy.animate({ fit: { eles: this.cy.elements(), padding: 36 } }, { duration: 240 });
        }
      }
    }

    setFilters(partial) {
      this.filters = { ...this.filters, ...partial };
    }

    async setData(graph) {
      this.allNodes = (graph.nodes || []).map((n) => ({ ...n }));
      this.allEdges = (graph.edges || []).map((e) => ({ ...e }));
      this.synapses = Array.isArray(graph.synapses) ? graph.synapses : [];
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

      // Keep mentioned orphans visible even when kind/strength filters hide
      // their (missing) edges — otherwise countries like Iraq disappear from
      // the board just because they only have solo news in the window.
      this.nodes = this.allNodes.filter((n) => {
        if (actorSet && actorSet.size > 0 && !actorSet.has(n.id)) return false;
        if (linked.has(n.id)) return true;
        return (n.mentions || 0) > 0;
      });

      this._syncCytoscape(Boolean(opts.relayout));
      if (this._focusId && !this.nodes.some((n) => n.id === this._focusId)) {
        this.clearFocus();
      } else if (this._focusId) {
        this.focusNode(this._focusId);
      }
    }

    _syncCytoscape(relayout) {
      const cy = this.cy;
      const nodeIds = new Set(this.nodes.map((n) => n.id));
      const linked = new Set();
      for (const e of this.edges) {
        linked.add(e.source);
        linked.add(e.target);
      }
      const edgeKey = (e) => `${e.source}|${e.target}|${kindOf(e)}`;
      const prevPos = {};
      cy.nodes().forEach((n) => {
        prevPos[n.id()] = { ...n.position() };
      });

      const elements = [];
      for (const n of this.nodes) {
        const size = 28 + Math.min(16, (n.activation || n.heat || 0) / 8);
        const flag = flagUrl(n.flag_code);
        const orphan = !linked.has(n.id);
        const item = {
          group: "nodes",
          data: {
            id: n.id,
            label: n.label || n.title_fa || n.id,
            size,
            flag: flag || undefined,
            region: n.region || n.group || "other",
            mentions: n.mentions || 0,
            heat: n.heat || 0,
            orphan,
          },
          classes: orphan ? "orphan" : undefined,
        };
        if (prevPos[n.id]) item.position = prevPos[n.id];
        elements.push(item);
      }

      this.edges.forEach((e, i) => {
        const id = e.id || `e:${edgeKey(e)}:${i}`;
        if (!nodeIds.has(e.source) || !nodeIds.has(e.target)) return;
        const kind = e.kind && COLORS[e.kind] ? e.kind : kindOf(e);
        const power = edgePower(e);
        const width = 1.4 + Math.min(6.5, power / 18);
        const directed = Boolean(e.directed) && kind === "conflict";
        const inferred = e.mode && e.mode !== "direct" && !(e.events > 0);
        elements.push({
          group: "edges",
          data: {
            id,
            source: e.source,
            target: e.target,
            color: COLORS[kind] || COLORS.entangled,
            width,
            kind,
            strength: power,
            arrow: directed ? "triangle" : "none",
            lineStyle: inferred ? "dashed" : "solid",
            payload: e,
          },
        });
      });

      cy.batch(() => {
        cy.elements().remove();
        cy.add(elements);
      });

      if (!elements.length) return;
      if (!this._hasSize()) return;

      const missingPos = this.nodes.some((n) => !prevPos[n.id]);
      if (relayout || missingPos || !this._laidOut) {
        cy.layout({
          name: "cose",
          animate: this._laidOut,
          animationDuration: 420,
          randomize: true,
          componentSpacing: 56,
          nodeRepulsion: () => 12000,
          idealEdgeLength: () => 96,
          edgeElasticity: () => 140,
          nestingFactor: 1.2,
          gravity: 0.7,
          numIter: 1400,
          initialTemp: 200,
          coolingFactor: 0.95,
          minTemp: 1.0,
          fit: true,
          padding: 40,
        }).run();
        this._laidOut = true;
      } else {
        cy.fit(cy.elements(), 40);
      }
    }

    resize() {
      if (!this.cy) return;
      this.cy.resize();
      if (!this._hasSize() || !this.cy.elements().length) return;
      if (!this._laidOut) {
        this._syncCytoscape(true);
        return;
      }
      this.cy.fit(this.cy.elements(), 40);
    }
  }

  window.TrustNeuralGraph = NeuralGraph;
})();
