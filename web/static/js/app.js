/* BinClean — shared UI helpers (no inline scripts; CSP-safe). */
(() => {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const csrf = document.querySelector('meta[name="csrf"]')?.content || "";

  function toast(msg, type = "ok") {
    const host = $("#toasts");
    if (!host || !msg) return;
    const el = document.createElement("div");
    el.className = "toast" + (type === "err" ? " is-err" : "");
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "icon");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", type === "err" ? "#i-alert" : "#i-check");
    svg.appendChild(use);
    const span = document.createElement("span");
    span.textContent = msg;
    el.append(svg, span);
    host.appendChild(el);
    setTimeout(() => {
      el.classList.add("is-out");
      setTimeout(() => el.remove(), 300);
    }, 4600);
  }

  async function api(url, opts = {}) {
    const headers = Object.assign(
      { Accept: "application/json", "X-CSRF-Token": csrf },
      opts.headers || {}
    );
    const res = await fetch(url, Object.assign({}, opts, { headers }));
    let data = null;
    try { data = await res.json(); } catch (_) { /* non-JSON */ }
    if (res.status === 401) {
      location.href = "/login";
      throw new Error("Please sign in again.");
    }
    if (!res.ok || !data || data.ok === false) {
      throw new Error((data && data.error) || `Request failed (${res.status})`);
    }
    return data;
  }

  function relTime(ts) {
    if (!ts) return "";
    const d = new Date(String(ts).replace(" ", "T") + "Z");
    if (isNaN(d)) return "";
    const s = (Date.now() - d.getTime()) / 1000;
    if (s < 60) return "just now";
    if (s < 3600) return Math.floor(s / 60) + "m ago";
    if (s < 86400) return Math.floor(s / 3600) + "h ago";
    if (s < 86400 * 30) return Math.floor(s / 86400) + "d ago";
    return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  }

  window.BC = { $, $$, csrf, toast, api, relTime };

  /* ------------------------------------------------ server toasts (?ok=) */
  const OK = {
    reported: "Report sent — the cleanup crew has been notified.",
    cleaned: "Marked cleaned — proof photo attached.",
    reopened: "Report moved back to the open queue.",
    deleted: "Report deleted.",
    registered: "Welcome aboard! Your account is ready.",
    loggedout: "Signed out. See you soon.",
  };
  const params = new URLSearchParams(location.search);
  const ok = params.get("ok");
  if (ok && OK[ok]) {
    toast(OK[ok]);
    params.delete("ok");
    const q = params.toString();
    history.replaceState({}, "", location.pathname + (q ? "?" + q : "") + location.hash);
  }

  /* --------------------------------------------------------- lightbox */
  let lightbox = null;
  function closeLightbox() {
    if (lightbox) { lightbox.remove(); lightbox = null; }
    document.removeEventListener("keydown", onKey);
  }
  function onKey(e) { if (e.key === "Escape") closeLightbox(); }
  function openLightbox(src, alt) {
    closeLightbox();
    lightbox = document.createElement("div");
    lightbox.className = "lightbox";
    lightbox.setAttribute("role", "dialog");
    lightbox.setAttribute("aria-label", alt || "Photo");
    const img = document.createElement("img");
    img.src = src;
    img.alt = alt || "";
    const btn = document.createElement("button");
    btn.className = "lightbox-close";
    btn.type = "button";
    btn.setAttribute("aria-label", "Close photo");
    btn.innerHTML = '<svg class="icon" style="width:20px;height:20px"><use href="#i-x"/></svg>';
    lightbox.append(img, btn);
    lightbox.addEventListener("click", closeLightbox);
    document.addEventListener("keydown", onKey);
    document.body.appendChild(lightbox);
    btn.focus();
  }
  document.addEventListener("click", (e) => {
    const t = e.target.closest("[data-lightbox]");
    if (t) {
      e.preventDefault();
      openLightbox(t.dataset.lightbox, t.dataset.lightboxAlt || t.querySelector("img")?.alt);
    }
  });

  /* ------------------------------------------------- confirm + autosubmit */
  document.addEventListener("submit", (e) => {
    const f = e.target.closest("form[data-confirm]");
    if (f && !window.confirm(f.dataset.confirm)) e.preventDefault();
  });
  $$("[data-autosubmit]").forEach((el) =>
    el.addEventListener("change", () => {
      if (el.form && el.form.requestSubmit) el.form.requestSubmit();
      else if (el.form) el.form.submit();
    })
  );

  /* ------------------------------------------------------ relative times */
  $$("[data-ts]").forEach((el) => {
    const t = relTime(el.dataset.ts);
    if (t) el.textContent = t;
  });

  /* -------------------------------------------------------- pw toggles */
  $$("[data-pw-toggle]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const input = document.getElementById(btn.dataset.pwToggle);
      if (!input) return;
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      btn.textContent = show ? "Hide" : "Show";
      btn.setAttribute("aria-pressed", String(show));
    });
  });

  /* ------------------------------------------------- before/after slider */
  $$(".ba").forEach((ba) => {
    const range = ba.querySelector(".ba-range");
    if (!range) return;
    const set = (v) => ba.style.setProperty("--pos", v + "%");
    range.addEventListener("input", () => set(range.value));
    set(range.value);
  });

  /* -------------------------------------------------------------- nav */
  const burger = $(".nav-burger");
  if (burger) {
    burger.addEventListener("click", () => {
      const links = $(".nav-links");
      if (!links) return;
      const open = links.classList.toggle("is-open");
      burger.setAttribute("aria-expanded", String(open));
    });
  }

  /* ----------------------------------------------------------- dialogs */
  $$("[data-close-dialog]").forEach((btn) =>
    btn.addEventListener("click", () => btn.closest("dialog")?.close())
  );
  $$("dialog").forEach((dlg) => {
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
  });
})();
