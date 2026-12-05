/* Report form — pin picker, GPS assist, photo preview. */
(() => {
  "use strict";
  const { $, toast } = window.BC;
  const form = $("#reportForm");
  if (!form) return;

  const map = L.map("pickMap").setView([12.9716, 77.5946], 13);
  L.tileLayer(
    "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
    {
      maxZoom: 19,
      attribution:
        'Tiles &copy; <a href="https://www.esri.com/">Esri</a> &mdash; Esri, HERE, Garmin, &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }
  ).addTo(map);

  const latInput = $("#lat");
  const lonInput = $("#lon");
  const mapCoords = $("#mapCoords");
  let marker = null;

  function setPin(lat, lon, label) {
    latInput.value = lat.toFixed(6);
    lonInput.value = lon.toFixed(6);
    if (marker) {
      marker.setLatLng([lat, lon]);
    } else {
      marker = L.marker([lat, lon], { draggable: true }).addTo(map);
      marker.on("dragend", () => {
        const ll = marker.getLatLng();
        setPin(ll.lat, ll.lng, "Dragged pin");
      });
    }
    mapCoords.textContent = `${label} · ${lat.toFixed(5)}, ${lon.toFixed(5)}`;
    $("#locTitle").textContent = "Pin set";
    $("#locDetail").textContent = "Wrong spot? Tap the map again or drag the pin.";
  }

  map.on("click", (e) => setPin(e.latlng.lat, e.latlng.lng, "Tapped map"));

  $("#locateBtn").addEventListener("click", () => {
    if (!window.isSecureContext) {
      toast("GPS needs HTTPS — open this site over https:// or tap the map instead.", "err");
      return;
    }
    if (!navigator.geolocation) {
      toast("Geolocation is not supported by this browser.", "err");
      return;
    }
    $("#locTitle").textContent = "Locating you…";
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const lat = pos.coords.latitude;
        const lon = pos.coords.longitude;
        setPin(lat, lon, `GPS ±${Math.round(pos.coords.accuracy)} m`);
        map.flyTo([lat, lon], 16, { duration: 0.6 });
      },
      () => {
        $("#locTitle").textContent = "Couldn't get your location";
        $("#locDetail").textContent = "Check browser permissions — or just tap the map.";
        toast("Couldn't get your location — tap the map to drop a pin instead.", "err");
      },
      { enableHighAccuracy: true, timeout: 12000 }
    );
  });

  /* ---------------------------------------------------------- photo */
  const fileInput = $("#fileInput");
  const dzEmpty = $("#dzEmpty");
  const dzPreview = $("#dzPreview");
  const previewImg = $("#previewImg");
  const fileMeta = $("#fileMeta");
  let objectUrl = null;

  function clearPhoto() {
    fileInput.value = "";
    if (objectUrl) { URL.revokeObjectURL(objectUrl); objectUrl = null; }
    previewImg.removeAttribute("src");
    dzPreview.hidden = true;
    dzEmpty.hidden = false;
  }

  function showFile() {
    const file = fileInput.files[0];
    if (!file) return;
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = URL.createObjectURL(file);
    previewImg.src = objectUrl;
    fileMeta.textContent = `${file.name} · ${(file.size / 1024 / 1024).toFixed(1)} MB`;
    dzEmpty.hidden = true;
    dzPreview.hidden = false;
  }

  $("#cameraBtn").addEventListener("click", () => {
    fileInput.setAttribute("capture", "environment");
    fileInput.click();
  });
  $("#galleryBtn").addEventListener("click", () => {
    fileInput.removeAttribute("capture");
    fileInput.click();
  });
  $("#dropzone").addEventListener("click", (e) => {
    if (e.target.closest("button")) return;
    fileInput.removeAttribute("capture");
    fileInput.click();
  });
  $("#dropzone").addEventListener("keydown", (e) => {
    if (e.target !== e.currentTarget) return; // let the photo buttons handle their own keys
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInput.removeAttribute("capture");
      fileInput.click();
    }
  });
  fileInput.addEventListener("change", showFile);
  $("#removeFileBtn").addEventListener("click", clearPhoto);

  /* ------------------------------------------------------ validation */
  $("#description").addEventListener("input", (e) => {
    $("#descCount").textContent = e.target.value.length;
  });

  const submitBtn = $("#submitBtn");
  const submitHtml = submitBtn.innerHTML;

  form.addEventListener("submit", (e) => {
    if (!latInput.value || !lonInput.value) {
      e.preventDefault();
      toast("Drop a pin on the map first — the location is required.", "err");
      return;
    }
    if (!fileInput.files.length) {
      e.preventDefault();
      toast("Please attach a photo of the bin.", "err");
      return;
    }
    submitBtn.disabled = true;
    submitBtn.textContent = "Sending…";
  });

  // Browsers restore pages from bfcache when the user hits Back — without this
  // the button stays disabled and the form can't be sent a second time.
  window.addEventListener("pageshow", () => {
    submitBtn.disabled = false;
    submitBtn.innerHTML = submitHtml;
  });
})();
