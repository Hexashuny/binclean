/* Admin dashboard — clean dialog + route planner. */
(() => {
  "use strict";
  const { $, $$, toast, api } = window.BC;

  /* ---------------------------------------------------- clean dialog */
  const dlg = $("#cleanDialog");
  const cleanForm = $("#cleanForm");
  const cleanFor = $("#cleanFor");
  const cleanBefore = $("#cleanBefore");
  if (dlg && cleanForm) {
    $$("[data-clean-open]").forEach((btn) =>
      btn.addEventListener("click", () => {
        cleanForm.action = "/admin/reports/" + btn.dataset.id + "/clean";
        cleanFor.textContent = "Report #" + btn.dataset.id + " — " + btn.dataset.title;
        if (cleanBefore) {
          if (btn.dataset.img) {
            cleanBefore.src = btn.dataset.img;
            cleanBefore.hidden = false;
          } else {
            cleanBefore.removeAttribute("src");
            cleanBefore.hidden = true;
          }
        }
        cleanForm.reset();
        dlg.showModal();
      })
    );
  }

  const tooltipEl = (text) => {
    const el = document.createElement("span");
    el.textContent = text;
    return el; // Leaflet treats strings as HTML — hand it a text node instead
  };

  /* ---------------------------------------------------- route planner */
  const mapEl = $("#routeMap");
  if (!mapEl) return;

  const map = L.map("routeMap", { maxZoom: 19 }).setView([12.9716, 77.5946], 12);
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

  const planBtn = $("#planBtn");
  const planBtnText = $("#planBtnText");
  const stopList = $("#routeStopList");
  const summary = $("#routeSummary");
  const startText = $("#startText");

  const items = new Map(); // id → { marker, cb, data }
  const selected = new Set();
  let start = null;
  let startMarker = null;
  let routeLayer = null;

  function startIcon() {
    return L.divIcon({
      className: "",
      html: '<span class="pin-start"></span>',
      iconSize: [22, 22],
      iconAnchor: [11, 11],
    });
  }

  function setStart(latlng) {
    start = latlng;
    if (startMarker) startMarker.setLatLng(latlng);
    else
      startMarker = L.marker(latlng, { icon: startIcon(), zIndexOffset: 1000 }).addTo(map);
    startText.textContent = `Start: ${latlng.lat.toFixed(5)}, ${latlng.lng.toFixed(5)}`;
    updateBtn();
  }

  map.on("click", (e) => setStart(e.latlng));

  $("#useMyLocBtn").addEventListener("click", () => {
    if (!window.isSecureContext) {
      toast("GPS needs HTTPS — tap the map to set the start point instead.", "err");
      return;
    }
    if (!navigator.geolocation) { toast("Geolocation is not supported.", "err"); return; }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const ll = L.latLng(pos.coords.latitude, pos.coords.longitude);
        setStart(ll);
        map.flyTo(ll, 14, { duration: 0.7 });
      },
      () => toast("Couldn't get your location — check browser permissions.", "err"),
      { enableHighAccuracy: true, timeout: 12000 }
    );
  });

  function updateBtn() {
    const n = selected.size;
    planBtn.disabled = !(start && n > 0);
    planBtnText.textContent = n > 0 ? `Generate route (${n})` : "Generate route";
  }

  function syncItem(id) {
    const it = items.get(id);
    if (!it || !it.marker) return;
    const on = selected.has(id);
    it.cb.checked = on;
    it.marker.setStyle(
      on
        ? { color: "#0e8a5f", fillColor: "#0e8a5f", radius: 10, weight: 3 }
        : { color: "#d64545", fillColor: "#d64545", radius: 7, weight: 2.5 }
    );
  }

  function toggle(id) {
    if (selected.has(id)) selected.delete(id);
    else selected.add(id);
    syncItem(id);
    updateBtn();
  }

  async function loadOpen() {
    try {
      const data = await api("/api/reports");
      const open = data.reports.filter((r) => r.status === "reported");
      // Work the queue oldest-first, same as the dashboard's open view.
      open.sort((a, b) => String(a.created_at || "").localeCompare(String(b.created_at || "")));
      stopList.innerHTML = "";
      items.clear();
      selected.clear();
      if (!open.length) {
        const p = document.createElement("p");
        p.className = "muted route-empty";
        p.textContent = "No open reports — everything is clean 🎉";
        stopList.appendChild(p);
        updateBtn();
        return;
      }
      const bounds = [];
      for (const r of open) {
        const label = document.createElement("label");
        label.className = "stop-item";
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.value = String(r.id);
        cb.addEventListener("change", () => {
          if (cb.checked) selected.add(r.id);
          else selected.delete(r.id);
          syncItem(r.id);
          updateBtn();
        });
        const title = document.createElement("span");
        title.className = "stop-title";
        title.textContent = r.title;
        const pin = document.createElement("span");
        pin.className = "stop-pin";
        pin.textContent = r.pincode || "";
        label.append(cb, title, pin);
        stopList.appendChild(label);

        const lat = parseFloat(r.latitude);
        const lon = parseFloat(r.longitude);
        const marker = L.circleMarker([lat, lon], {
          radius: 7, color: "#d64545", fillColor: "#d64545", fillOpacity: 0.85,
          weight: 2.5, bubblingMouseEvents: false,
        }).addTo(map);
        marker.on("click", () => toggle(r.id));
        marker.bindTooltip(tooltipEl(r.title), { direction: "top", offset: [0, -6] });

        items.set(r.id, { marker, cb, data: r });
        bounds.push([lat, lon]);
      }
      if (bounds.length) map.fitBounds(bounds, { padding: [36, 36], maxZoom: 14 });
      updateBtn();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  $("#selectAllBtn").addEventListener("click", () => {
    for (const [id] of items) { selected.add(id); syncItem(id); }
    updateBtn();
  });
  $("#clearSelBtn").addEventListener("click", () => {
    selected.clear();
    for (const [id] of items) syncItem(id);
    updateBtn();
  });

  function orderStopList(stops) {
    // Reorder the sidebar to match driving order and show each leg distance.
    const frag = document.createDocumentFragment();
    stops.forEach((s, i) => {
      const it = items.get(s.id);
      if (!it) return;
      const label = it.cb.closest("label");
      let leg = label.querySelector(".stop-leg");
      if (!leg) {
        leg = document.createElement("span");
        leg.className = "stop-leg";
        label.appendChild(leg);
      }
      leg.textContent = (i === 0 ? "" : "+") + s.leg_km.toFixed(1) + " km";
      frag.appendChild(label);
    });
    stopList.appendChild(frag); // moving existing nodes preserves their listeners
  }

  function fillPrintSheet(data) {
    const ol = $("#printStops");
    if (!ol) return;
    ol.innerHTML = "";
    $("#printMeta").textContent =
      `${data.stops.length} stops · ${data.total_km.toFixed(1)} km · ~${data.minutes} min · ` +
      `start ${start.lat.toFixed(5)}, ${start.lng.toFixed(5)} · ` +
      new Date().toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    data.stops.forEach((s) => {
      const li = document.createElement("li");
      const t = document.createElement("div");
      t.className = "print-stop-title";
      t.textContent = s.title;
      const m = document.createElement("div");
      m.className = "print-stop-meta";
      m.textContent = `${s.pincode || "—"} · ${s.latitude.toFixed(5)}, ${s.longitude.toFixed(5)} · leg ${s.leg_km.toFixed(1)} km`;
      li.append(t, m);
      ol.appendChild(li);
    });
  }

  function drawRoute(data) {
    if (routeLayer) routeLayer.remove();
    routeLayer = L.layerGroup().addTo(map);
    L.polyline(data.line, {
      color: "#0e8a5f", weight: 4, opacity: 0.9, dashArray: "7 9", lineCap: "round",
    }).addTo(routeLayer);
    data.stops.forEach((s, i) => {
      L.marker([s.latitude, s.longitude], {
        icon: L.divIcon({
          className: "pin-stop",
          html: `<span>${i + 1}</span>`,
          iconSize: [26, 26],
          iconAnchor: [13, 13],
        }),
        zIndexOffset: 500,
      })
        .addTo(routeLayer)
        .bindTooltip(tooltipEl(`${i + 1}. ${s.title}`), { direction: "top", offset: [0, -8] });
    });
    map.fitBounds(L.latLngBounds(data.line.map(([la, lo]) => [la, lo])), { padding: [40, 40] });
    orderStopList(data.stops);
    fillPrintSheet(data);
    $("#sumStops").textContent = String(data.stops.length);
    $("#sumKm").textContent = data.total_km.toFixed(1);
    $("#sumMin").textContent = String(data.minutes);
    const link = $("#gmapsLink");
    link.href = data.gmaps_url;
    link.hidden = false;
    summary.hidden = false;
  }

  async function plan() {
    if (!start || !selected.size) return;
    planBtn.disabled = true;
    try {
      const data = await api("/api/route", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          start_lat: start.lat,
          start_lon: start.lng,
          ids: [...selected],
        }),
      });
      drawRoute(data);
    } catch (err) {
      toast(err.message, "err");
    } finally {
      updateBtn();
    }
  }

  planBtn.addEventListener("click", plan);
  const printBtn = $("#printBtn");
  if (printBtn) printBtn.addEventListener("click", () => window.print());
  loadOpen();
})();
