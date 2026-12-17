import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api.js";

// Horus — God's Eye View mode. A separate full-screen public-OSINT
// globe; entering/leaving it changes nothing about the main Aries
// UI. Say or type "Switch to Horus" in Aries, "Switch to Aries"
// (or Esc / ✕) to come back. Anyone with Aries can use Horus.
// Public data only: aircraft, earthquakes, ISS, places.

const LAYERS = [
  { id: "aircraft", label: "Aircraft", color: "#7dd7ff" },
  { id: "quakes", label: "Earthquakes", color: "#ffb347" },
  { id: "iss", label: "ISS", color: "#b78bff" },
  { id: "places", label: "Places", color: "#f6ecd9" },
];
const D2R = Math.PI / 180;

function project(lat, lon, rotLon, rotLat, R, cx, cy) {
  const la = lat * D2R, lo = (lon - rotLon) * D2R, ph = rotLat * D2R;
  const x = Math.cos(la) * Math.sin(lo);
  const y = Math.sin(la) * Math.cos(ph) - Math.cos(la) * Math.cos(lo) * Math.sin(ph);
  const z = Math.sin(la) * Math.sin(ph) + Math.cos(la) * Math.cos(lo) * Math.cos(ph);
  return { x: cx + x * R, y: cy - y * R, visible: z > 0.02, z };
}

export default function Horus({ onExit }) {
  const canvasRef = useRef(null);
  const [layersOn, setLayersOn] = useState({ aircraft: true, quakes: true, iss: true, places: true });
  const [feeds, setFeeds] = useState(null);
  const [note, setNote] = useState("Opening the eye…");
  const [selected, setSelected] = useState(null);
  const [query, setQuery] = useState("");
  const view = useRef({ rotLon: -10, rotLat: 18, zoom: 1, drag: null, auto: true });
  const stateRef = useRef({ feeds, layersOn });
  stateRef.current = { feeds, layersOn };

  const refresh = useCallback(async () => {
    try {
      const r = await api.horusFeeds();
      setFeeds(r.layers);
      const counts = LAYERS.map((l) => `${l.label} ${(r.layers[l.id]?.items || []).length}`).join(" · ");
      setNote(counts + " — public data, can be delayed.");
    } catch (e) {
      setNote(`Feeds unreachable (${e.message}). Globe still works.`);
    }
  }, []);

  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 60000);
    const key = (e) => { if (e.key === "Escape") onExit(); };
    window.addEventListener("keydown", key);
    return () => { clearInterval(t); window.removeEventListener("keydown", key); };
  }, [refresh, onExit]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    let raf;
    const draw = () => {
      const dpr = window.devicePixelRatio || 1;
      const w = canvas.clientWidth, h = canvas.clientHeight;
      if (canvas.width !== w * dpr) { canvas.width = w * dpr; canvas.height = h * dpr; }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const v = view.current;
      if (v.auto && !v.drag) v.rotLon += 0.03;
      const R = Math.min(w, h) * 0.42 * v.zoom, cx = w / 2, cy = h / 2;
      ctx.clearRect(0, 0, w, h);
      // Globe body + rim
      const grad = ctx.createRadialGradient(cx - R * 0.35, cy - R * 0.35, R * 0.1, cx, cy, R);
      grad.addColorStop(0, "#1b2a4a"); grad.addColorStop(0.75, "#0a1226"); grad.addColorStop(1, "#05070f");
      ctx.beginPath(); ctx.arc(cx, cy, R, 0, Math.PI * 2); ctx.fillStyle = grad; ctx.fill();
      ctx.strokeStyle = "rgba(125,215,255,0.55)"; ctx.lineWidth = 1.4; ctx.stroke();
      // Graticule
      ctx.strokeStyle = "rgba(125,215,255,0.16)"; ctx.lineWidth = 1;
      for (let lon = -180; lon < 180; lon += 20) {
        ctx.beginPath();
        for (let lat = -90; lat <= 90; lat += 4) {
          const p = project(lat, lon, v.rotLon, v.rotLat, R, cx, cy);
          if (!p.visible) continue;
          ctx.lineTo(p.x, p.y);
        }
        ctx.stroke();
      }
      for (let lat = -60; lat <= 60; lat += 20) {
        ctx.beginPath();
        for (let lon = -180; lon <= 180; lon += 4) {
          const p = project(lat, lon, v.rotLon, v.rotLat, R, cx, cy);
          if (!p.visible) continue;
          ctx.lineTo(p.x, p.y);
        }
        ctx.stroke();
      }
      // Markers
      const { feeds: f, layersOn: on } = stateRef.current;
      if (f) {
        for (const layer of LAYERS) {
          if (!on[layer.id]) continue;
          ctx.fillStyle = layer.color;
          for (const item of f[layer.id]?.items || []) {
            const p = project(item.lat, item.lon, v.rotLon, v.rotLat, R, cx, cy);
            if (!p.visible) continue;
            const r = layer.id === "quakes" ? 2 + (item.mag || 4) * 0.7
              : layer.id === "iss" ? 5 : layer.id === "places" ? 3 : 1.8;
            ctx.globalAlpha = 0.35 + p.z * 0.65;
            ctx.beginPath(); ctx.arc(p.x, p.y, r, 0, Math.PI * 2); ctx.fill();
            if (layer.id === "iss" || layer.id === "places") {
              ctx.globalAlpha = 0.9; ctx.font = "11px system-ui";
              ctx.fillText(item.name, p.x + 7, p.y - 5);
            }
          }
          ctx.globalAlpha = 1;
        }
      }
      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(raf);
  }, []);

  function onPointerDown(e) {
    view.current.drag = { x: e.clientX, y: e.clientY, rotLon: view.current.rotLon, rotLat: view.current.rotLat, moved: false };
  }
  function onPointerMove(e) {
    const d = view.current.drag;
    if (!d) return;
    const dx = e.clientX - d.x, dy = e.clientY - d.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) d.moved = true;
    view.current.rotLon = d.rotLon - dx * 0.35;
    view.current.rotLat = Math.max(-80, Math.min(80, d.rotLat + dy * 0.3));
  }
  function onPointerUp(e) {
    const d = view.current.drag;
    view.current.drag = null;
    if (!d || d.moved) return;
    // Click: nearest visible marker wins.
    const canvas = canvasRef.current, rect = canvas.getBoundingClientRect();
    const w = canvas.clientWidth, h = canvas.clientHeight;
    const v = view.current, R = Math.min(w, h) * 0.42 * v.zoom;
    let best = null, bestDist = 26;
    if (feeds) for (const layer of LAYERS) {
      if (!layersOn[layer.id]) continue;
      for (const item of feeds[layer.id]?.items || []) {
        const p = project(item.lat, item.lon, v.rotLon, v.rotLat, R, w / 2, h / 2);
        if (!p.visible) continue;
        const dist = Math.hypot(p.x - (e.clientX - rect.left), p.y - (e.clientY - rect.top));
        if (dist < bestDist) { bestDist = dist; best = { ...item, layer: layer.label }; }
      }
    }
    setSelected(best);
  }
  function onWheel(e) {
    view.current.zoom = Math.max(0.7, Math.min(2.6, view.current.zoom * (e.deltaY < 0 ? 1.1 : 0.9)));
  }
  function flyTo(item) {
    view.current.rotLon = item.lon;
    view.current.rotLat = Math.max(-80, Math.min(80, item.lat));
    view.current.auto = false;
    setSelected(item);
  }
  function search(e) {
    e.preventDefault();
    const q = query.trim().toLowerCase();
    if (!q || !feeds) return;
    for (const layer of LAYERS) {
      const hit = (feeds[layer.id]?.items || []).find((i) => i.name.toLowerCase().includes(q));
      if (hit) { flyTo({ ...hit, layer: layer.label }); return; }
    }
    setNote(`No live marker matches “${query}”. Try Accra, ISS, or an aircraft callsign.`);
  }
  function command(text) {
    const t = text.toLowerCase();
    if (/switch to aries|exit horus|close horus/.test(t)) return onExit();
    for (const layer of LAYERS) {
      if (t.includes(layer.id) || t.includes(layer.label.toLowerCase())) {
        setLayersOn((s) => ({ ...s, [layer.id]: !s[layer.id] }));
        return;
      }
    }
    setQuery(text);
  }

  return (
    <div className="horus" role="dialog" aria-label="Horus — God's Eye View">
      <canvas ref={canvasRef} className="horus-globe"
        onPointerDown={onPointerDown} onPointerMove={onPointerMove}
        onPointerUp={onPointerUp} onWheel={onWheel} />
      <header className="horus-head">
        <div>
          <h2>𓂀 HORUS</h2>
          <p>God's Eye View — public data only</p>
        </div>
        <button className="pill" onClick={onExit}>Switch to Aries ✕</button>
      </header>
      <div className="horus-layers" role="group" aria-label="Horus layers">
        {LAYERS.map((l) => (
          <button key={l.id} className="pill" aria-pressed={layersOn[l.id]}
            onClick={() => setLayersOn((s) => ({ ...s, [l.id]: !s[l.id] }))}>
            <span className="horus-dot" style={{ background: l.color }} />
            {l.label} {feeds ? `(${(feeds[l.id]?.items || []).length})` : ""}
          </button>
        ))}
        <button className="pill" aria-pressed={view.current.auto}
          onClick={() => { view.current.auto = !view.current.auto; setNote(view.current.auto ? "Globe rotating." : "Globe held. Drag to turn it."); }}>
          Rotate
        </button>
        <button className="pill" onClick={refresh}>Refresh feeds</button>
      </div>
      <form className="horus-search" onSubmit={search}>
        <input value={query} onChange={(e) => setQuery(e.target.value)}
          placeholder="Find a place, aircraft, ISS… or type a layer to toggle it"
          aria-label="Search Horus" />
        <button type="submit" className="pill"
          onClick={(e) => { if (/switch|aircraft|quake|iss|places/i.test(query)) { e.preventDefault(); command(query); } }}>
          Go
        </button>
      </form>
      {selected && (
        <div className="horus-card">
          <strong>{selected.name}</strong>
          <span>{selected.layer || selected.kind} · {selected.lat.toFixed(2)}°, {selected.lon.toFixed(2)}°</span>
          {selected.detail && <span>{selected.detail}</span>}
          <button className="pill" onClick={() => setSelected(null)}>Close</button>
        </div>
      )}
      <footer className="horus-foot">{note} Drag to turn · scroll to zoom · click a marker.</footer>
    </div>
  );
}
