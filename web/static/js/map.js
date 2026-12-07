/* Live map — clustered reports, filters, geolocation, auto refresh. */
(() => {
  "use strict";
  const { $, toast, api, relTime } = window.BC;
  if (!$("#map")) return;

  const map = L.map("map", { zoomControl: true, maxZoom: 19 }).setView([12.9716, 77.5946], 12);
  // Esri's street tiles only go to z17 in many areas — z18+ would be a
  // "Map data not available" placeholder — so close-in zooms (where the exact
  // bin matters) switch the same layer to satellite imagery, which has real
  // tiles all the way down.
  const streetUrl = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}";
  const imageryUrl = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}";
  const tiles = L.tileLayer(streetUrl, {
    maxZoom: 19,
    attribution:
      'Tiles &copy; <a href="https://www.esri.com/">Esri</a> &mdash; Esri, HERE, Garmin, &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &middot; Imagery &copy; Esri, Maxar, Earthstar Geographics, GIS User Community',
  });
  tiles.getTileUrl = (c) =>
    (c.z >= 18 ? imageryUrl : streetUrl)
      .replace("{z}", c.z).replace("{y}", c.y).replace("{x}", c.x);
  tiles.addTo(map);

  const cluster = L.markerClusterGroup
    ? L.markerClusterGroup({ showCoverageOnHover: false, maxClusterRadius: 54 })
    : L.layerGroup();
  map.addLayer(cluster);

  let filter = "all";
  let reports = [];
  let meMarker = null;

  function pinIcon(status) {
    return L.divIcon({
      className: "",
      html: `<span class="pin-dot ${status === "cleaned" ? "pin-clean" : "pin-open"}"></span>`,
      iconSize: [16, 16],
      iconAnchor: [8, 8],
    });
  }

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
    pill.className = "status-pill " + (r.status === "cleaned" ? "is-cleaned" : "is-open");
    pill.textContent = r.status === "cleaned" ? "Cleaned" : "Open";
    el.appendChild(pill);

    const title = document.createElement("strong");
    title.textContent = r.title;
    el.appendChild(title);

    const meta = document.createElement("div");
    meta.className = "popup-meta";
    meta.textContent = `${r.pincode || "—"} · ${r.reporter_name || "Citizen"} · ${relTime(r.created_at)}`;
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

  function render() {
    cluster.clearLayers();
    let open = 0;
    for (const r of reports) {
      if (r.status === "reported") open += 1;
      if (filter !== "all" && r.status !== filter) continue;
      const m = L.marker([parseFloat(r.latitude), parseFloat(r.longitude)], {
        icon: pinIcon(r.status),
      });
      m.bindPopup(popupFor(r));
      m.__report = r;
      cluster.addLayer(m);
    }
    const shown = filter === "all" ? reports.length : reports.filter((r) => r.status === filter).length;
    $("#mapCount").textContent = `${shown} report${shown === 1 ? "" : "s"} · ${open} open`;
    $("#mapStatus").textContent =
      "Updated " + new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  let fitted = false;
  function fitAll() {
    if (fitted) return;
    if (new URLSearchParams(location.search).get("focus")) { fitted = true; return; }
    if (!reports.length) return;
    fitted = true;
    map.fitBounds(
      reports.map((r) => [parseFloat(r.latitude), parseFloat(r.longitude)]),
      { padding: [60, 60], maxZoom: 14 }
    );
  }

  // Only redraw when the server says something changed (count + latest id).
  // Otherwise every 15 s poll would tear down open popups for nothing.
  let lastSig = "";
  async function load() {
    try {
      const data = await api("/api/reports");
      const sig = `${data.count}:${data.latest}:${data.cleaned}`;
      if (sig === lastSig) {
        $("#mapStatus").textContent =
          "Updated " + new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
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

  let focused = false;
  function focusFromUrl() {
    if (focused) return;
    const id = new URLSearchParams(location.search).get("focus");
    if (!id) { focused = true; return; }
    const r = reports.find((x) => String(x.id) === id);
    if (!r) return;
    let target = null;
    cluster.eachLayer((m) => {
      if (m.__report && String(m.__report.id) === id) target = m;
    });
    if (!target) return;
    focused = true;
    map.setView([parseFloat(r.latitude), parseFloat(r.longitude)], 16);
    const open = () => target.openPopup();
    setTimeout(() => {
      if (cluster.zoomToShowLayer) cluster.zoomToShowLayer(target, open);
      else open();
    }, 350);
  }

  /* ------------------------------------------------------- controls */
  document.querySelectorAll("[data-filter]").forEach((chip) => {
    chip.addEventListener("click", () => {
      filter = chip.dataset.filter;
      document.querySelectorAll("[data-filter]").forEach((c) => {
        c.classList.toggle("is-active", c === chip);
        c.setAttribute("aria-pressed", c === chip ? "true" : "false");
      });
      render();
    });
  });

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

  // Skip auto-refresh while a popup (or tooltip) is open — re-rendering would
  // yank it shut mid-read.
  const busy = () => !!document.querySelector(".leaflet-popup, .leaflet-tooltip");
  load();
  setInterval(() => { if (!document.hidden && !busy()) load(); }, 15000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !busy()) load(); });
})();
