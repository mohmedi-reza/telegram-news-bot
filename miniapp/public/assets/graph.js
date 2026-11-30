(() => {
  const COLORS = {
    conflict: "#d86b52",
    cooperation: "#6fbf9a",
    entangled: "#c6b07a",
    node: "#e7efe8",
    glow: "rgba(127,191,154,0.35)",
  };

  class NeuralGraph {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.nodes = [];
      this.edges = [];
      this.particles = [];
      this.t = 0;
      this.running = false;
      this._ro = new ResizeObserver(() => this.resize());
      this._ro.observe(canvas.parentElement || canvas);
    }

    setData(graph) {
      const layout = graph.layout || {};
      const rawNodes = (graph.nodes || []).filter((n) => n.mentions > 0 || n.activation > 0);
      const ids = new Set(rawNodes.map((n) => n.id));
      this.nodes = rawNodes.map((n) => {
        const seed = layout[n.id] || { x: 0.5, y: 0.5 };
        return {
          ...n,
          x: seed.x,
          y: seed.y,
          vx: 0,
          vy: 0,
          r: 10 + Math.min(18, (n.activation || 0) / 8),
        };
      });
      this.edges = (graph.edges || [])
        .filter((e) => ids.has(e.source) && ids.has(e.target))
        .map((e) => ({ ...e }));
      this.particles = [];
      for (const e of this.edges.slice(0, 16)) {
        const n = Math.max(1, Math.round((e.strength || e.match || 20) / 35));
        for (let i = 0; i < n; i++) {
          this.particles.push({
            edge: e,
            t: Math.random(),
            speed: 0.002 + Math.random() * 0.004,
          });
        }
      }
      this.resize();
      if (!this.running) {
        this.running = true;
        this.loop();
      }
    }

    resize() {
      const parent = this.canvas.parentElement;
      const w = parent?.clientWidth || 720;
      const h = Math.max(360, parent?.clientHeight || 520);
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

    step() {
      const map = this.nodeMap();
      // Forces
      for (const n of this.nodes) {
        n.vx *= 0.86;
        n.vy *= 0.86;
      }
      // Repulsion
      for (let i = 0; i < this.nodes.length; i++) {
        for (let j = i + 1; j < this.nodes.length; j++) {
          const a = this.nodes[i];
          const b = this.nodes[j];
          let dx = (a.x - b.x) * this.w;
          let dy = (a.y - b.y) * this.h;
          let dist = Math.hypot(dx, dy) || 1;
          const force = 1200 / (dist * dist);
          const fx = (dx / dist) * force;
          const fy = (dy / dist) * force;
          a.vx += fx / this.w;
          a.vy += fy / this.h;
          b.vx -= fx / this.w;
          b.vy -= fy / this.h;
        }
      }
      // Springs along edges
      for (const e of this.edges) {
        const a = map[e.source];
        const b = map[e.target];
        if (!a || !b) continue;
        let dx = (b.x - a.x) * this.w;
        let dy = (b.y - a.y) * this.h;
        const dist = Math.hypot(dx, dy) || 1;
        const ideal = 110 + (100 - Math.min(100, e.strength || e.match || 0)) * 0.7;
        const pull = ((dist - ideal) / dist) * 0.015 * ((e.strength || 40) / 100);
        a.vx += dx * pull / this.w;
        a.vy += dy * pull / this.h;
        b.vx -= dx * pull / this.w;
        b.vy -= dy * pull / this.h;
      }
      // Center gravity
      for (const n of this.nodes) {
        n.vx += (0.5 - n.x) * 0.01;
        n.vy += (0.5 - n.y) * 0.01;
        n.x = Math.min(0.92, Math.max(0.08, n.x + n.vx));
        n.y = Math.min(0.9, Math.max(0.1, n.y + n.vy));
      }
      for (const p of this.particles) {
        p.t += p.speed;
        if (p.t > 1) p.t -= 1;
      }
    }

    draw() {
      const ctx = this.ctx;
      const w = this.w;
      const h = this.h;
      ctx.clearRect(0, 0, w, h);

      // Soft vignette rings
      const g = ctx.createRadialGradient(w * 0.5, h * 0.45, 20, w * 0.5, h * 0.45, h * 0.55);
      g.addColorStop(0, "rgba(127,191,154,0.05)");
      g.addColorStop(1, "transparent");
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, w, h);

      const map = this.nodeMap();
      // Edges
      for (const e of this.edges) {
        const a = map[e.source];
        const b = map[e.target];
        if (!a || !b) continue;
        const color = COLORS[e.kind] || COLORS.entangled;
        const alpha = 0.18 + Math.min(0.55, (e.strength || e.match || 0) / 160);
        ctx.beginPath();
        ctx.strokeStyle = hexAlpha(color, alpha);
        ctx.lineWidth = 1 + Math.min(5, (e.strength || 0) / 22);
        ctx.moveTo(a.x * w, a.y * h);
        const mx = (a.x + b.x) / 2;
        const my = (a.y + b.y) / 2 - 0.04;
        ctx.quadraticCurveTo(mx * w, my * h, b.x * w, b.y * h);
        ctx.stroke();
      }

      // Synapse particles
      for (const p of this.particles) {
        const e = p.edge;
        const a = map[e.source];
        const b = map[e.target];
        if (!a || !b) continue;
        const t = p.t;
        const mx = (a.x + b.x) / 2;
        const my = (a.y + b.y) / 2 - 0.04;
        const x =
          (1 - t) * (1 - t) * a.x + 2 * (1 - t) * t * mx + t * t * b.x;
        const y =
          (1 - t) * (1 - t) * a.y + 2 * (1 - t) * t * my + t * t * b.y;
        ctx.beginPath();
        ctx.fillStyle = hexAlpha(COLORS[e.kind] || COLORS.entangled, 0.9);
        ctx.arc(x * w, y * h, 2.2, 0, Math.PI * 2);
        ctx.fill();
      }

      // Nodes
      for (const n of this.nodes) {
        const x = n.x * w;
        const y = n.y * h;
        const pulse = 1 + Math.sin(this.t * 0.04 + n.activation) * 0.04;
        const r = n.r * pulse;

        ctx.beginPath();
        ctx.fillStyle = COLORS.glow;
        ctx.arc(x, y, r * 2.2, 0, Math.PI * 2);
        ctx.fill();

        ctx.beginPath();
        ctx.fillStyle = "#0c1a22";
        ctx.strokeStyle = hexAlpha(COLORS.entangled, 0.7);
        ctx.lineWidth = 1.5;
        ctx.arc(x, y, r, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = COLORS.node;
        ctx.font = "600 12px Vazirmatn, Sora, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "top";
        ctx.fillText(n.label || n.id, x, y + r + 6);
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
