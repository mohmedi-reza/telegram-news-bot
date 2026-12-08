(() => {
  // Stance colors — match CSS tokens (Apple light)
  const COLORS = {
    conflict: "#ff3b30", // negative / red
    cooperation: "#34c759", // positive / green
    entangled: "#ffcc00", // mixed / yellow
    neutral: "#8e8e93",
  };
  const COLOR_BY_NAME = {
    red: COLORS.conflict,
    green: COLORS.cooperation,
    yellow: COLORS.entangled,
    neutral: COLORS.neutral,
  };
  const EMOJI = {
    conflict: "⚔️",
    cooperation: "🕊️",
    entangled: "⚖️",
    neutral: "•",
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

  class NeuralGraph {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.nodes = [];
      this.edges = [];
      this.particles = [];
      this.synapses = [];
      this.flags = {};
      this.filters = { kind: "all", actors: null, minStrength: 0 };
      this.t = 0;
      this.running = false;
      this._ro = new ResizeObserver(() => this.resize());
      this._ro.observe(canvas.parentElement || canvas);
    }

    setFilters(partial) {
      this.filters = { ...this.filters, ...partial };
    }

    async setData(graph) {
      const layout = graph.layout || {};
      this.allNodes = (graph.nodes || []).map((n) => {
        const seed = layout[n.id] || { x: 0.5, y: 0.5 };
        return {
          ...n,
          seedX: seed.x,
          seedY: seed.y,
          x: seed.x,
          y: seed.y,
          vx: 0,
          vy: 0,
          r: 15 + Math.min(7, (n.activation || 0) / 14),
        };
      });
      this.allEdges = (graph.edges || []).map((e) => ({ ...e }));
      this.synapses = Array.isArray(graph.synapses) ? graph.synapses : [];
      await this.preloadFlags(this.allNodes);
      this.applyFilters();
      this.resize();
      if (!this.running) {
        this.running = true;
        this.loop();
      }
    }

    async preloadFlags(nodes) {
      const tasks = [];
      for (const n of nodes) {
        const code = n.flag_code;
        if (!code || this.flags[code]) continue;
        const url = flagUrl(code);
        if (!url) continue;
        tasks.push(
          new Promise((resolve) => {
            const img = new Image();
            img.crossOrigin = "anonymous";
            img.onload = () => {
              this.flags[code] = img;
              resolve();
            };
            img.onerror = () => resolve();
            img.src = url;
          })
        );
      }
      await Promise.all(tasks);
    }

    edgePower(e) {
      const s = Number(e?.strength);
      const m = Number(e?.match);
      const vals = [s, m].filter((v) => Number.isFinite(v));
      return vals.length ? Math.max(...vals) : 0;
    }

    applyFilters() {
      const { kind, actors, minStrength } = this.filters;
      const actorSet = actors instanceof Set ? actors : null;
      const kindActive = kind && kind !== "all";
      const strengthActive = Number(minStrength) > 0;

      this.edges = this.allEdges.filter((e) => {
        if (kindActive && e.kind !== kind) return false;
        if (strengthActive && this.edgePower(e) < minStrength) return false;
        // Toggle mode: both ends must be enabled, otherwise hide the link.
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

      // Kind/strength → only nodes on surviving edges.
      // Actor toggles alone → keep mentioned countries that are still enabled.
      this.nodes = this.allNodes.filter((n) => {
        if (actorSet && actorSet.size > 0 && !actorSet.has(n.id)) return false;
        if (kindActive || strengthActive) return linked.has(n.id);
        return linked.has(n.id) || (n.mentions || 0) > 0;
      });

      this.rebuildPulses();
    }

    kindFromStance(stance, polarity, fallback) {
      if (stance && STANCE_TO_KIND[stance]) return STANCE_TO_KIND[stance];
      if (fallback) return fallback;
      const pol = Number(polarity) || 0;
      if (pol < -0.15) return "conflict";
      if (pol > 0.15) return "cooperation";
      if (Math.abs(pol) < 0.05) return "neutral";
      return "entangled";
    }

    /** News-based pulses: each synapse sends emoji toward both countries */
    rebuildPulses() {
      this.particles = [];
      const edgeByPair = new Map();
      for (const e of this.edges) {
        const key = [e.source, e.target].sort().join("|");
        edgeByPair.set(key, e);
      }

      // Keep count low so small emoji stay readable
      const synapses = (this.synapses || []).slice(0, 12);
      let built = 0;
      for (const s of synapses) {
        const a = s.a || s.source;
        const b = s.b || s.target;
        if (!a || !b) continue;
        const edge = edgeByPair.get([a, b].sort().join("|"));
        if (!edge) continue;
        const kind = this.kindFromStance(s.stance, s.polarity, edge.kind);
        const tension = Math.max(20, Number(s.tension) || edge.strength || 40);
        const speed = 0.0012 + Math.min(0.0025, (Number(s.recency) || 0.5) * 0.0025);
        for (const toward of [edge.source, edge.target]) {
          this.particles.push({
            edge,
            toward,
            kind,
            tension,
            t: Math.random(),
            speed: speed * (0.9 + Math.random() * 0.25),
            phase: Math.random() * Math.PI * 2,
          });
          built += 1;
        }
      }

      if (!built) {
        for (const e of this.edges.filter((x) => x.mode === "direct" || !x.mode).slice(0, 4)) {
          for (const toward of [e.source, e.target]) {
            this.particles.push({
              edge: e,
              toward,
              kind: e.kind || "entangled",
              tension: Math.max(40, e.strength || 40),
              t: Math.random(),
              speed: 0.0014 + Math.random() * 0.0012,
              phase: Math.random() * Math.PI * 2,
            });
          }
        }
      }
    }

    resize() {
      const parent = this.canvas.parentElement;
      const w = parent?.clientWidth || 720;
      const h = parent?.clientHeight || 460;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      this.canvas.width = Math.floor(w * dpr);
      this.canvas.height = Math.floor(h * dpr);
      this.canvas.style.width = `${w}px`;
      this.canvas.style.height = `${h}px`;
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.w = w;
      this.h = h;
    }

    nodeMap() {
      const m = {};
      for (const n of this.nodes) m[n.id] = n;
      return m;
    }

    /** Preferred pixel gap between node centers */
    idealGap() {
      const n = Math.max(2, this.nodes.length);
      const area = this.w * this.h;
      return Math.min(280, Math.max(170, Math.sqrt(area / n) * 0.95));
    }

    edgeCurve(a, b) {
      const w = this.w;
      const h = this.h;
      const ax = a.x * w;
      const ay = a.y * h;
      const bx = b.x * w;
      const by = b.y * h;
      const dx = bx - ax;
      const dy = by - ay;
      const dist = Math.hypot(dx, dy) || 1;
      // Gentle perpendicular bend — short arcs, not dramatic loops
      const side = (a.id.charCodeAt(0) + b.id.charCodeAt(0)) % 2 === 0 ? 1 : -1;
      const bend = Math.min(28, dist * 0.12) * side;
      const mx = (ax + bx) / 2 - (dy / dist) * bend;
      const my = (ay + by) / 2 + (dx / dist) * bend;
      return { ax, ay, bx, by, mx, my };
    }

    pointOnCurve(c, t) {
      const x = (1 - t) * (1 - t) * c.ax + 2 * (1 - t) * t * c.mx + t * t * c.bx;
      const y = (1 - t) * (1 - t) * c.ay + 2 * (1 - t) * t * c.my + t * t * c.by;
      return { x, y };
    }

    tangentOnCurve(c, t) {
      const dx = 2 * (1 - t) * (c.mx - c.ax) + 2 * t * (c.bx - c.mx);
      const dy = 2 * (1 - t) * (c.my - c.ay) + 2 * t * (c.by - c.my);
      const len = Math.hypot(dx, dy) || 1;
      return { dx: dx / len, dy: dy / len };
    }

    tAtDistance(c, cx, cy, radius, fromEnd) {
      let lo = fromEnd ? 0.35 : 0.02;
      let hi = fromEnd ? 0.98 : 0.65;
      for (let i = 0; i < 14; i++) {
        const mid = (lo + hi) / 2;
        const p = this.pointOnCurve(c, mid);
        const d = Math.hypot(p.x - cx, p.y - cy);
        if (fromEnd) {
          if (d > radius) lo = mid;
          else hi = mid;
        } else {
          if (d > radius) hi = mid;
          else lo = mid;
        }
      }
      return fromEnd ? hi : lo;
    }

    /** Slim open chevron — stroke only, no heavy filled triangle */
    drawChevron(x, y, ang, color, size = 7) {
      const ctx = this.ctx;
      ctx.save();
      ctx.translate(x, y);
      ctx.rotate(ang);
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      ctx.beginPath();
      ctx.moveTo(-size, -size * 0.62);
      ctx.lineTo(0, 0);
      ctx.lineTo(-size, size * 0.62);
      ctx.stroke();
      ctx.restore();
    }

    /** Tiny stance emoji traveling on edges — upright, not rotated */
    drawEmblem(kind, x, y, _ang, scale, alpha) {
      const ctx = this.ctx;
      const emoji = EMOJI[kind] || EMOJI.neutral;
      const size = Math.max(9, Math.min(13, 9 + (scale - 8) * 0.6));
      ctx.save();
      ctx.globalAlpha = Math.max(0.55, Math.min(0.95, alpha));
      ctx.font = `${size}px "Apple Color Emoji","Segoe UI Emoji","Noto Color Emoji",sans-serif`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(emoji, x, y);
      ctx.restore();
    }

    step() {
      const map = this.nodeMap();
      const ideal = this.idealGap();
      const nodes = this.nodes;

      // Edge springs → settle near ideal gap
      for (const e of this.edges) {
        const a = map[e.source];
        const b = map[e.target];
        if (!a || !b) continue;
        const dx = (b.x - a.x) * this.w;
        const dy = (b.y - a.y) * this.h;
        const dist = Math.hypot(dx, dy) || 1;
        const force = ((dist - ideal) / dist) * 0.0011;
        const fx = (dx / this.w) * force;
        const fy = (dy / this.h) * force;
        a.vx += fx;
        a.vy += fy;
        b.vx -= fx;
        b.vy -= fy;
      }

      // Pairwise repulsion so logos don't crowd
      for (let i = 0; i < nodes.length; i++) {
        for (let j = i + 1; j < nodes.length; j++) {
          const a = nodes[i];
          const b = nodes[j];
          const dx = (b.x - a.x) * this.w;
          const dy = (b.y - a.y) * this.h;
          const dist = Math.hypot(dx, dy) || 1;
          const minDist = ideal * 0.92;
          if (dist >= minDist) continue;
          const push = ((minDist - dist) / dist) * 0.0022;
          const fx = (dx / this.w) * push;
          const fy = (dy / this.h) * push;
          a.vx -= fx;
          a.vy -= fy;
          b.vx += fx;
          b.vy += fy;
        }
      }

      for (const n of nodes) {
        n.vx *= 0.78;
        n.vy *= 0.78;
        n.x += n.vx;
        n.y += n.vy;
        // Soft anchor — keep geo feel without collapsing gaps
        n.x += ((n.seedX ?? n.x) - n.x) * 0.035;
        n.y += ((n.seedY ?? n.y) - n.y) * 0.035;
        n.x = Math.min(0.88, Math.max(0.12, n.x));
        n.y = Math.min(0.84, Math.max(0.16, n.y));
      }

      for (const p of this.particles) {
        p.t += p.speed;
        if (p.t > 1) p.t -= 1;
      }
    }

    drawFlag(n, x, y, r) {
      const ctx = this.ctx;
      const img = this.flags[n.flag_code];
      ctx.save();
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.closePath();
      ctx.clip();
      if (img) {
        ctx.drawImage(img, x - r, y - r, r * 2, r * 2);
      } else {
        ctx.fillStyle = "#dfe3ea";
        ctx.fill();
        ctx.fillStyle = "#1c1c1e";
        ctx.font = `${Math.floor(r)}px system-ui, sans-serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(n.flag || "•", x, y + 1);
      }
      ctx.restore();

      ctx.beginPath();
      ctx.arc(x, y, r + 1.2, 0, Math.PI * 2);
      ctx.strokeStyle = "rgba(0,0,0,0.08)";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }

    draw() {
      const ctx = this.ctx;
      const w = this.w;
      const h = this.h;
      ctx.clearRect(0, 0, w, h);

      const map = this.nodeMap();
      const chevrons = [];

      const ordered = [...this.edges].sort((a, b) => {
        const rank = (e) => (e.mode === "direct" ? 2 : e.mode === "bridge" ? 1 : 0);
        return rank(a) - rank(b);
      });

      for (const e of ordered) {
        const a = map[e.source];
        const b = map[e.target];
        if (!a || !b) continue;
        const color =
          COLOR_BY_NAME[e.color] || COLORS[e.kind] || COLORS.neutral;
        const direct = e.mode === "direct" || !e.mode;
        const hot = Math.min(1, (e.tension || Math.abs(e.relation_score) || 0) / 100);
        // Solid for all — direct = stronger/thicker; tension boosts opacity
        const alpha = direct ? 0.45 + hot * 0.5 : 0.2 + hot * 0.25;
        const c = this.edgeCurve(a, b);
        const ar = (a.mentions ? a.r : 12) + 6;
        const br = (b.mentions ? b.r : 12) + 6;
        const tipPad = direct ? 10 : 8;

        const t0 = this.tAtDistance(c, c.ax, c.ay, ar, false);
        const t1 = this.tAtDistance(c, c.bx, c.by, br + tipPad, true);
        const tEnd = Math.max(t0 + 0.1, Math.min(0.9, t1));
        const p0 = this.pointOnCurve(c, t0);
        const p1 = this.pointOnCurve(c, tEnd);
        const midT = (t0 + tEnd) / 2;
        const pm = this.pointOnCurve(c, midT);
        const sc = { ax: p0.x, ay: p0.y, bx: p1.x, by: p1.y, mx: pm.x, my: pm.y };

        ctx.beginPath();
        ctx.strokeStyle = hexAlpha(color, alpha);
        ctx.lineWidth = direct
          ? 1.2 + Math.min(3.2, ((e.tension || e.strength || 0) / 36))
          : 0.8 + Math.min(1.4, (e.strength || 0) / 70);
        ctx.lineCap = "round";
        ctx.setLineDash([]);
        ctx.moveTo(sc.ax, sc.ay);
        ctx.quadraticCurveTo(sc.mx, sc.my, sc.bx, sc.by);
        ctx.stroke();

        if (direct) {
          const tan = this.tangentOnCurve(c, tEnd);
          chevrons.push({
            x: p1.x,
            y: p1.y,
            ang: Math.atan2(tan.dy, tan.dx),
            color: hexAlpha(color, 0.95),
            size: 6.5,
          });
        }
      }

      // Flags first, then emblems on top — so icons are never hidden
      for (const n of this.nodes) {
        const x = n.x * w;
        const y = n.y * h;
        const active = (n.mentions || 0) > 0;
        const r = active ? n.r : 11;
        if (!active) ctx.globalAlpha = 0.35;
        this.drawFlag(n, x, y, r);
        ctx.globalAlpha = 1;
      }

      const hits = {};
      for (const p of this.particles) {
        const e = p.edge;
        const a = map[e.source];
        const b = map[e.target];
        if (!a || !b) continue;
        const c = this.edgeCurve(a, b);
        const clear = 14;
        const ar = (a.mentions ? a.r : 12) + clear;
        const br = (b.mentions ? b.r : 12) + clear;
        const t0 = this.tAtDistance(c, c.ax, c.ay, ar, false);
        const t1 = this.tAtDistance(c, c.bx, c.by, br, true);
        const span = Math.max(0.18, t1 - t0);

        const towardTarget = p.toward === e.target;
        const u = towardTarget ? p.t : 1 - p.t;
        const t = t0 + u * span;
        const { x, y } = this.pointOnCurve(c, t);
        const kind = p.kind || e.kind || "entangled";
        const alpha = p.t > 0.9 ? 0.35 + (1 - p.t) * 2 : 0.78;
        const scale = 8 + Math.min(3, (p.tension || 30) / 35);
        const tan = this.tangentOnCurve(c, t);
        const face = towardTarget ? 1 : -1;
        const ang = Math.atan2(tan.dy * face, tan.dx * face);

        this.drawEmblem(kind, x, y, ang, scale, alpha);

        if (p.t > 0.9) {
          const id = p.toward;
          if (!hits[id] || hits[id].tension < p.tension) {
            hits[id] = { kind, tension: p.tension, age: p.t };
          }
        }
      }

      for (const n of this.nodes) {
        const hit = hits[n.id];
        if (!hit) continue;
        const x = n.x * w;
        const y = n.y * h;
        const r = (n.mentions ? n.r : 11) + 5;
        const hc = COLORS[hit.kind] || COLORS.entangled;
        const glow = (hit.age - 0.9) / 0.1;
        ctx.beginPath();
        ctx.strokeStyle = hexAlpha(hc, 0.35 + 0.5 * (1 - glow));
        ctx.lineWidth = 3;
        ctx.arc(x, y, r + glow * 6, 0, Math.PI * 2);
        ctx.stroke();
      }

      for (const job of chevrons) {
        this.drawChevron(job.x, job.y, job.ang, job.color, job.size);
      }
    }

    loop = () => {
      this.t += 1;
      this.step();
      this.draw();
      requestAnimationFrame(this.loop);
    };
  }

  function hexAlpha(hex, a) {
    const h = hex.replace("#", "");
    const r = parseInt(h.slice(0, 2), 16);
    const g = parseInt(h.slice(2, 4), 16);
    const b = parseInt(h.slice(4, 6), 16);
    return `rgba(${r},${g},${b},${a})`;
  }

  window.TrustNeuralGraph = NeuralGraph;
})();
