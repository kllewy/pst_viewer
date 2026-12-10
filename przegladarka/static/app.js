(function () {
  "use strict";

  // --- wybór archiwum ---
  var archSel = document.getElementById("archive-select");
  if (archSel) {
    archSel.addEventListener("change", function () {
      location.href = "/?a=" + encodeURIComponent(archSel.value);
    });
  }

  // --- filtry ---
  var filtBtn = document.querySelector(".filt-toggle");
  var filters = document.querySelector(".filters");
  if (filtBtn && filters) {
    filtBtn.addEventListener("click", function () {
      filters.hidden = !filters.hidden;
      filtBtn.setAttribute("aria-expanded", String(!filters.hidden));
    });
    document.addEventListener("click", function (e) {
      if (!filters.hidden && !e.target.closest(".search")) filters.hidden = true;
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") filters.hidden = true;
    });
  }

  // nie wysyłaj pustych pól formularza (krótszy, czytelniejszy adres)
  var form = document.getElementById("search-form");
  if (form) {
    form.addEventListener("submit", function () {
      Array.prototype.forEach.call(form.elements, function (el) {
        if (el.name && el.name !== "a" && el.value === "" && el.type !== "submit") el.disabled = true;
      });
    });
  }

  // --- lista i podgląd ---
  var rows = document.getElementById("rows");
  var preview = document.getElementById("preview");
  if (!rows || !preview) return;
  var current = null;
  var loadToken = 0;

  function setUrl(id) {
    var u = new URL(location.href);
    if (id) u.searchParams.set("m", id); else u.searchParams.delete("m");
    history.replaceState(null, "", u.toString());
  }

  function fitFrame(frame) {
    try {
      var doc = frame.contentDocument;
      if (!doc) return;
      var h = Math.max(doc.documentElement.scrollHeight, doc.body ? doc.body.scrollHeight : 0);
      frame.style.height = (h + 24) + "px";
      frame.style.flex = "none";
    } catch (e) { /* inna domena - zostaw domyślną wysokość */ }
  }

  function wirePanel() {
    var frame = preview.querySelector("iframe.body");
    if (frame) {
      frame.addEventListener("load", function () {
        fitFrame(frame);
        // obrazy doładowują się później - dopasuj ponownie
        try {
          Array.prototype.forEach.call(frame.contentDocument.images, function (img) {
            if (!img.complete) img.addEventListener("load", function () { fitFrame(frame); });
          });
        } catch (e) {}
      });
    }
    var hb = preview.querySelector("[data-headers]");
    var pre = preview.querySelector("pre.headers");
    if (hb && pre) {
      hb.addEventListener("click", function () {
        if (!pre.hidden) { pre.hidden = true; return; }
        if (pre.dataset.loaded) { pre.hidden = false; return; }
        fetch(hb.dataset.headers).then(function (r) { return r.text(); }).then(function (t) {
          pre.textContent = t; pre.dataset.loaded = "1"; pre.hidden = false;
        });
      });
    }
    var eb = preview.querySelector("[data-ext]");
    if (eb && frame) {
      eb.addEventListener("click", function () {
        frame.src = eb.dataset.ext;
        eb.disabled = true;
        eb.lastChild.textContent = "Obrazy z internetu wczytane";
      });
    }
  }

  function open(id, focusRow) {
    var row = rows.querySelector('.row[data-id="' + id + '"]');
    if (current) current.classList.remove("sel");
    current = row;
    if (row) {
      row.classList.add("sel");
      if (focusRow) row.scrollIntoView({ block: "nearest" });
    }
    var token = ++loadToken;
    preview.classList.add("open");
    fetch("/m/" + id + "/panel").then(function (r) {
      if (!r.ok) return r.text().then(function (t) { throw new Error(t || ("Błąd " + r.status)); });
      return r.text();
    }).then(function (html) {
      if (token !== loadToken) return;
      preview.innerHTML = html;
      preview.scrollTop = 0;
      wirePanel();
      setUrl(id);
    }).catch(function (err) {
      if (token !== loadToken) return;
      preview.innerHTML = '<div class="alert"></div>';
      preview.firstChild.textContent = err.message;
    });
  }

  rows.addEventListener("click", function (e) {
    var row = e.target.closest(".row");
    if (row) { open(row.dataset.id, false); rows.focus({ preventScroll: true }); }
  });

  document.addEventListener("keydown", function (e) {
    var tag = (e.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "select" || tag === "textarea") return;
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "j" && e.key !== "k") return;
    var all = rows.querySelectorAll(".row");
    if (!all.length) return;
    var idx = current ? Array.prototype.indexOf.call(all, current) : -1;
    var down = e.key === "ArrowDown" || e.key === "j";
    var next = all[Math.min(all.length - 1, Math.max(0, idx + (down ? 1 : -1)))];
    if (next && next !== current) { e.preventDefault(); open(next.dataset.id, true); }
  });

  var initial = new URL(location.href).searchParams.get("m");
  if (initial) open(initial, true);
})();
