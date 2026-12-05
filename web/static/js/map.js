/* Live map — report pins, geolocation, auto refresh. */
(() => {
  "use strict";
  const { $, toast, api, relTime } = window.BC;
  if (!$("#map")) return;

  const map = L.map("map", { zoomControl: true }).setView([12.9716, 77.5946], 12);
  L.tileLayer(
    "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
    {
      maxZoom: 19,
      attribution:
        'Tiles &copy; <a href="https://www.esri.com/">Esri</a> &mdash; Esri, HERE, Garmin, &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }
  ).addTo(map);

  const layer = L.layerGroup().addTo(map);
  const markers = new Map(); // report id -> marker, for ?focus=<id>
  let reports = [];
  let meMarker = null;

  const pinIcon = L.divIcon({
    className: "",
    html: '<span class="pin-dot pin-open"></span>',
    iconSize: [16, 16],
    iconAnchor: [8, 8],
  });

  function popupFor(r) {
    const el = document.createElement("div");
    el.className = "popup-card";
    if (r.image) {
      const img = document.createElement("img");
      img.src = "/uploads/" + r.image.replace(/\.[^.]+$/, "") + "t.jpg";
      img.alt = "";
      img.loading = "lazy";
      el.appendChild(img);
    }
    const pill = document.createElement("span");
    pill.className = "status-pill is-open";
    pill.textContent = "Open";
    el.appendChild(pill);

    const title = document.createElement("strong");
    title.textContent = r.title;
    el.appendChild(title);

    const desc = document.createElement("p");
    desc.className = "popup-desc";
    desc.textContent = r.description;
    el.appendChild(desc);

    const meta = document.createElement("div");
    meta.className = "popup-meta";
    meta.textContent = `${r.username} · ${relTime(r.created_at)}`;
    el.appendChild(meta);

    const actions = document.createElement("div");
    actions.className = "popup-actions";
    const details = document.createElement("a");
    details.href = "/reports/" + r.id;
    details.textContent = "Details";
    actions.appendChild(details);
    const link = document.createElement("a");
    link.href = `https://www.google.com/maps?q=${r.latitude},${r.longitude}`;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = "Google Maps ↗";
    actions.appendChild(link);
    el.appendChild(actions);
    return el;
  }

  function stampStatus() {
    $("#mapStatus").textContent =
      "Updated " + new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function render() {
    layer.clearLayers();
    markers.clear();
    for (const r of reports) {
      const m = L.marker([parseFloat(r.latitude), parseFloat(r.longitude)], { icon: pinIcon });
      m.bindPopup(popupFor(r));
      layer.addLayer(m);
      markers.set(String(r.id), m);
    }
    $("#mapCount").textContent = `${reports.length} report${reports.length === 1 ? "" : "s"}`;
    stampStatus();
  }

  let fitted = false;
  function fitAll() {
    if (fitted || !reports.length) return;
    fitted = true;
    map.fitBounds(
      reports.map((r) => [parseFloat(r.latitude), parseFloat(r.longitude)]),
      { padding: [60, 60], maxZoom: 14 }
    );
  }

  // Coming from a detail page's "Show on map": zoom to that report and open it.
  let focused = false;
  function focusFromUrl() {
    if (focused) return;
    const id = new URLSearchParams(location.search).get("focus");
    if (!id) { focused = true; return; }
    const r = reports.find((x) => String(x.id) === id);
    if (!r) return;
    focused = true;
    map.setView([parseFloat(r.latitude), parseFloat(r.longitude)], 16);
    const m = markers.get(id);
    if (m) setTimeout(() => m.openPopup(), 350);
  }

  // Only redraw when the server says something changed (count + latest id).
  // Otherwise every 15 s poll would tear down open popups for nothing.
  let lastSig = "";
  async function load() {
    try {
      const data = await api("/api/reports");
      const sig = `${data.count}:${data.latest}`;
      if (sig === lastSig) {
        stampStatus();
        return;
      }
      lastSig = sig;
      reports = data.reports;
      render();
      fitAll();
      focusFromUrl();
    } catch (err) {
      $("#mapStatus").textContent = "⚠ " + err.message;
    }
  }

  $("#refreshBtn").addEventListener("click", () => load());

  $("#locateBtn").addEventListener("click", () => {
    if (!window.isSecureContext) {
      toast("GPS needs HTTPS — open this site over https:// to use your location.", "err");
      return;
    }
    if (!navigator.geolocation) { toast("Geolocation is not supported by this browser.", "err"); return; }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const ll = [pos.coords.latitude, pos.coords.longitude];
        const icon = L.divIcon({ className: "", html: '<span class="pin-me"></span>', iconSize: [16, 16], iconAnchor: [8, 8] });
        if (meMarker) meMarker.setLatLng(ll);
        else meMarker = L.marker(ll, { icon }).addTo(map);
        map.flyTo(ll, 15, { duration: 0.8 });
      },
      () => toast("Couldn't get your location — check browser permissions.", "err"),
      { enableHighAccuracy: true, timeout: 12000 }
    );
  });

  // Skip auto-refresh while a popup is open — re-rendering would yank it shut.
  const busy = () => !!document.querySelector(".leaflet-popup");
  load();
  setInterval(() => { if (!document.hidden && !busy()) load(); }, 15000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !busy()) load(); });
})();
