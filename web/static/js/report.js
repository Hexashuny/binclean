/* Report form — GPS, map pin, photo compression, XHR progress. */
(() => {
  "use strict";
  const { $, toast, csrf } = window.BC;
  if (!$("#reportForm")) return;

  const latEl = $("#lat"), lonEl = $("#lon");
  const locStatus = $("#locStatus"), locTitle = $("#locTitle"), locDetail = $("#locDetail");
  const mapCoords = $("#mapCoords");
  const fileInput = $("#fileInput"), dzPreview = $("#dzPreview"), dzEmpty = $("#dzEmpty");
  const previewImg = $("#previewImg"), fileMeta = $("#fileMeta");
  const form = $("#reportForm"), submitBtn = $("#submitBtn"), submitHtml = submitBtn.innerHTML;
  const progress = $("#progress"), progressBar = $("#progressBar");
  const successPanel = $("#successPanel");

  let selectedFile = null;
  let marker = null;
  let hasPin = false;
  let pinEpoch = 0; // bumps whenever any pin is placed; stale GPS fixes compare against it
  let pinSource = null; // "camera" | "gps" | "tap" | "unverified" | null
  let expectedSource = null; // set by whichever button opens the picker
  const pendingNativeCaptures = [];
  // Registered before any map init so a fast native bridge can never miss us;
  // the real handler below drains this queue once setPin exists.
  window.__bcNativeCapture = (...args) => pendingNativeCaptures.push(args);

  /* ------------------------------------------------------------ map */
  const map = L.map("pickMap", { scrollWheelZoom: false, maxZoom: 19 }).setView([13.13, 77.6], 12);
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

  function setPin(lat, lng, fromGps) {
    hasPin = true;
    pinEpoch += 1;
    pinSource = fromGps ? "gps" : "tap";
    latEl.value = lat;
    lonEl.value = lng;
    const ll = [lat, lng];
    if (marker) marker.setLatLng(ll);
    else {
      marker = L.marker(ll, { draggable: true }).addTo(map);
      marker.on("dragend", () => {
        const p = marker.getLatLng();
        pinSource = "tap";
        latEl.value = p.lat;
        lonEl.value = p.lng;
        mapCoords.textContent = `Pinned at ${p.lat.toFixed(5)}, ${p.lng.toFixed(5)}`;
      });
    }
    map.setView(ll, Math.max(map.getZoom(), 15));
    mapCoords.textContent = `Pinned at ${lat.toFixed(5)}, ${lng.toFixed(5)}`;
    if (fromGps) {
      locStatus.className = "loc-status is-ok";
      locTitle.textContent = "Location captured";
      locDetail.textContent = `${lat.toFixed(4)}, ${lng.toFixed(4)} — tap the map to adjust`;
    } else {
      locStatus.className = "loc-status is-ok";
      locTitle.textContent = "Pin dropped on the map";
      locDetail.textContent = `${lat.toFixed(4)}, ${lng.toFixed(4)} — drag the pin to fine-tune`;
    }
  }

  map.on("click", (e) => setPin(e.latlng.lat, e.latlng.lng, false));

  /* Bin QR codes carry the spot: /report?lat=..&lng=..&title=..
     Scanning a bin's poster should not leave the citizen waiting on GPS or
     dragging a pin — the form opens already pointed at the right bin. */
  (function prefillFromQr() {
    const qp = new URLSearchParams(location.search);
    const lat = Number(qp.get("lat")), lng = Number(qp.get("lng"));
    const okCoord = Number.isFinite(lat) && Number.isFinite(lng)
      && Math.abs(lat) <= 90 && Math.abs(lng) <= 180 && (lat !== 0 || lng !== 0);
    if (!okCoord) return;
    setPin(lat, lng, false);
    pinSource = "qr";
    locTitle.textContent = "Location from the bin QR";
    locDetail.textContent = `${lat.toFixed(5)}, ${lng.toFixed(5)} — drag the pin if it's off`;
    const title = (qp.get("title") || "").trim().slice(0, 120);
    const titleEl = $("#title");
    if (title && titleEl && !titleEl.value) titleEl.value = title;
  })();

  /* Android app bridge: the built-in geotagged camera reports the capture
     coordinates here right after handing the stamped photo to the file input. */
  function nativeCapture(lat, lon, iso, acc) {
    lat = Number(lat);
    lon = Number(lon);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
    setPin(lat, lon, true);
    pinSource = "camera";
    const accTxt = acc > 0 ? ` (±${Math.round(acc)} m)` : "";
    locTitle.textContent = "Location from camera";
    locDetail.textContent = `${lat.toFixed(5)}, ${lon.toFixed(5)}${accTxt} — stamped on the photo`;
    const capAt = $("#capturedAt"), capSrc = $("#captureSource");
    if (capAt) capAt.value = typeof iso === "string" ? iso : "";
    if (capSrc) capSrc.value = "camera";
    toast("Photo location captured by the in-app camera.");
  }
  window.__bcNativeCapture = nativeCapture;
  pendingNativeCaptures.splice(0).forEach((args) => nativeCapture(...args));

  function gpsError(err) {
    locStatus.className = "loc-status is-err";
    locTitle.textContent = "Couldn't get GPS location";
    locDetail.textContent =
      err && err.code === 1
        ? "Location permission denied — tap the map to drop a pin instead."
        : "GPS unavailable — tap the map to drop a pin instead.";
  }

  // Geolocation only works on secure origins (HTTPS or localhost). Over plain
  // HTTP every geolocation call fails, so be honest up front instead of
  // firing a request that can only error.
  const canGeo = window.isSecureContext && !!navigator.geolocation;

  function locate(automatic) {
    if (!canGeo) {
      gpsError(null);
      return;
    }
    // An automatic page-load fix must never overwrite a pin that already has a
    // known, better provenance (camera stamp or the bin's own QR); only an
    // explicit "Locate" tap may replace them.
    if (automatic && (pinSource === "camera" || pinSource === "qr")) return;
    locStatus.className = "loc-status";
    locTitle.textContent = "Detecting your location…";
    locDetail.textContent = "This can take a few seconds with GPS.";
    const epoch = pinEpoch;
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        // A late automatic fix must not stomp a pin the user placed meanwhile.
        if (automatic && pinEpoch !== epoch) return;
        setPin(pos.coords.latitude, pos.coords.longitude, true);
      },
      gpsError,
      { enableHighAccuracy: true, timeout: 12000, maximumAge: 30000 }
    );
  }
  const locateBtn = $("#locateBtn");
  if (canGeo) {
    locate(true);
  } else {
    locateBtn.hidden = true;
    locTitle.textContent = "Pin the bin on the map";
    locDetail.textContent = "Tap the map to drop a pin — GPS needs HTTPS.";
  }
  locateBtn.addEventListener("click", () => locate(false));

  /* ----------------------------------------------------------- photo */
  const cameraBtn = $("#cameraBtn"), galleryBtn = $("#galleryBtn");

  cameraBtn.addEventListener("click", () => {
    fileInput.setAttribute("capture", "environment");
    expectedSource = "camera";
    fileInput.click();
  });
  galleryBtn.addEventListener("click", () => {
    fileInput.removeAttribute("capture");
    expectedSource = "gallery";
    fileInput.click();
  });
  $("#dropzone").addEventListener("click", (e) => {
    // Ignore synthetic clicks (fileInput.click() from the buttons bubbles up
    // here — stripping capture= here would cancel the camera before it opens).
    if (!e.isTrusted || e.target.closest("button")) return;
    if (dzEmpty.hidden) return; // preview visible — don't reopen picker
    fileInput.removeAttribute("capture"); // plain dropzone opens the gallery
    expectedSource = "gallery";
    fileInput.click();
  });
  $("#dropzone").addEventListener("keydown", (e) => {
    if (e.target !== e.currentTarget) return; // photo buttons handle their own keys
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInput.removeAttribute("capture");
      expectedSource = "gallery";
      fileInput.click();
    }
  });

  function humanSize(b) {
    return b >= 1024 * 1024 ? (b / (1024 * 1024)).toFixed(1) + " MB" : Math.round(b / 1024) + " KB";
  }

  async function compress(file) {
    // Goal: keep uploads small on mobile data without visible quality loss.
    try {
      const bmp = await createImageBitmap(file);
      const max = 1600;
      const scale = Math.min(1, max / Math.max(bmp.width, bmp.height));
      if (scale === 1 && file.size < 900 * 1024) return file;
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(bmp.width * scale);
      canvas.height = Math.round(bmp.height * scale);
      canvas.getContext("2d").drawImage(bmp, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((res) => canvas.toBlob(res, "image/jpeg", 0.85));
      return blob || file;
    } catch (_) {
      return file;
    }
  }

  async function acceptFile(file) {
    if (!file) return;
    if (!file.type.startsWith("image/")) {
      toast("Please choose an image file.", "err");
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      toast("Photo is larger than 10 MB — please pick a smaller one.", "err");
      return;
    }
    const original = file.size;
    const out = await compress(file);
    selectedFile = out instanceof File ? out : new File([out], "photo.jpg", { type: "image/jpeg" });
    const url = URL.createObjectURL(selectedFile);
    previewImg.src = url;
    dzEmpty.hidden = true;
    dzPreview.hidden = false;
    fileMeta.textContent =
      selectedFile.size < original
        ? `${humanSize(original)} → ${humanSize(selectedFile.size)} (optimised)`
        : humanSize(selectedFile.size);

    const capAt = $("#capturedAt"), capSrc = $("#captureSource");
    // Anything that didn't come through the camera button (drag-and-drop, the
    // plain dropzone) is treated as a gallery pick, so a previous photo's
    // stamped provenance never sticks to a new file.
    if (expectedSource !== "camera") {
      if (capSrc) capSrc.value = "gallery";
      if (capAt) capAt.value = "";
      if (pinSource === "camera") {
        pinSource = "unverified";
        locTitle.textContent = "Photo changed — re-check the pin";
        locDetail.textContent = "The stamped location belonged to the previous photo.";
      }
    } else {
      if (capSrc) capSrc.value = "camera";
    }
    expectedSource = null;
  }

  fileInput.addEventListener("change", () => acceptFile(fileInput.files[0]));

  const dz = $("#dropzone");
  ["dragover", "dragenter"].forEach((ev) =>
    dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("is-drag"); })
  );
  ["dragleave", "drop"].forEach((ev) =>
    dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("is-drag"); })
  );
  dz.addEventListener("drop", (e) => acceptFile(e.dataTransfer.files[0]));

  $("#removeFileBtn").addEventListener("click", () => {
    selectedFile = null;
    fileInput.value = "";
    dzPreview.hidden = true;
    dzEmpty.hidden = false;
    const capAt = $("#capturedAt"), capSrc = $("#captureSource");
    if (capAt) capAt.value = "";
    if (capSrc) capSrc.value = "";
    if (pinSource === "camera" || pinSource === "unverified") {
      // The pin belonged to the removed photo — clear it so stale coordinates
      // can't ride along with the next file.
      if (marker) { marker.remove(); marker = null; }
      hasPin = false;
      pinSource = null;
      latEl.value = "";
      lonEl.value = "";
      mapCoords.textContent = "No pin yet — use GPS or tap the map.";
      locStatus.className = "loc-status";
      locTitle.textContent = "Pin the bin on the map";
      locDetail.textContent = canGeo
        ? "Use Locate or tap the map to set the spot."
        : "Tap the map to drop a pin — GPS needs HTTPS.";
    }
  });

  /* ------------------------------------------------------ char counter */
  const desc = $("#description"), descCount = $("#descCount");
  const syncCount = () => { descCount.textContent = String(desc.value.length); };
  desc.addEventListener("input", syncCount);
  syncCount();

  /* ---------------------------------------------------------- submit */
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (!selectedFile) { toast("Add a photo of the bin first.", "err"); return; }
    if (!hasPin || !latEl.value || !lonEl.value) {
      toast("Set the location — allow GPS or tap the map.", "err");
      return;
    }
    const fd = new FormData();
    fd.append("title", $("#title").value.trim());
    fd.append("description", desc.value.trim());
    fd.append("latitude", latEl.value);
    fd.append("longitude", lonEl.value);
    fd.append("csrf", csrf);
    fd.append("image", selectedFile, selectedFile.name || "photo.jpg");
    // Provenance from the Android app's geotagged camera (hidden inputs).
    const capAt = $("#capturedAt"), capSrc = $("#captureSource");
    if (capAt && capAt.value) fd.append("captured_at", capAt.value);
    if (capSrc && capSrc.value) fd.append("capture_source", capSrc.value);

    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/report");
    xhr.setRequestHeader("Accept", "application/json");
    xhr.setRequestHeader("X-CSRF-Token", csrf);
    xhr.upload.onprogress = (ev) => {
      if (!ev.lengthComputable) return;
      progress.hidden = false;
      progressBar.style.width = Math.round((ev.loaded / ev.total) * 100) + "%";
    };
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch (_) { /* ignore */ }
      submitBtn.disabled = false;
      submitBtn.classList.remove("is-loading");
      progress.hidden = true;
      progressBar.style.width = "0";
      if (xhr.status === 401) { location.href = "/login"; return; }
      if (xhr.status >= 200 && xhr.status < 300 && data && data.ok) {
        $("#viewOnMapBtn").href = "/map?focus=" + data.id;
        $(".report-layout").hidden = true;
        successPanel.hidden = false;
        window.scrollTo({ top: 0, behavior: "smooth" });
      } else {
        toast((data && data.error) || "Could not submit the report — please try again.", "err");
      }
    };
    xhr.onerror = () => {
      submitBtn.disabled = false;
      progress.hidden = true;
      toast("Network error — check your connection and try again.", "err");
    };
    submitBtn.disabled = true;
    submitBtn.textContent = "Uploading…";
    progress.hidden = false;
    progressBar.style.width = "2%";
    xhr.send(fd);
    xhr.addEventListener("loadend", () => {
      // textContent swallowed the icon — put the button back exactly as it was.
      submitBtn.innerHTML = submitHtml;
    });
  });

  // Browsers restore pages from bfcache when the user hits Back — make sure the
  // button is never left disabled or label-less from a previous attempt.
  window.addEventListener("pageshow", (e) => {
    if (!e.persisted) return;
    submitBtn.disabled = false;
    submitBtn.innerHTML = submitHtml;
  });
})();
