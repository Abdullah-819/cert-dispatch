/* Screen 2: live dashboard driven by the SSE stream, with a filterable recipient table. */
(function () {
  var el = CD.el;
  var PAGE = 50;

  CD.view("dashboard", function (root, id) {
    var es = null, reloadTimer = null, closed = false;
    var state = "", filter = "", query = "", offset = 0, total = 0;
    var rows = {}; // recipient id -> <tr>

    var title = el("h1", { text: "Campaign" });
    var stateBadge = el("span");
    var live = el("span", { class: "live", text: "connecting" });
    var errBox = el("div");
    var bar = el("div");
    var pct = el("div", { class: "small", text: "0%" });
    var counterBoxes = {};
    var counters = el("div", { class: "counters" });
    ["total", "sent", "failed", "pending", "invalid", "unknown"].forEach(function (k) {
      var b = el("b", { text: "0" });
      counterBoxes[k] = b;
      counters.appendChild(el("div", { class: "counter " + k }, [b, el("span", { text: k })]));
    });

    var pauseBtn = el("button", { class: "secondary", text: "Pause", onclick: function () { act("pause"); } });
    var resumeBtn = el("button", { text: "Resume…", onclick: showResume });
    var retryBtn = el("button", { class: "secondary", text: "Retry failed", onclick: function () { retry("failed"); } });
    var retryUnk = el("button", { class: "danger", text: "Retry unknown…", onclick: function () {
      if (window.confirm("Unknown means the message MAY already have been delivered. Check your Sent folder first. Re-send these anyway?")) retry("unknown");
    } });
    var exportLink = el("a", { class: "btn secondary", text: "Export issues (CSV)", href: "/api/campaigns/" + id + "/export?status=invalid,failed,unknown" });
    var resumeBox = el("div", { class: "rbox" });

    var headTile = el("div", { class: "card tile t-title" }, [title, el("div", {}, [stateBadge, " ", live]), errBox]);
    var progTile = el("div", { class: "card tile t-prog" }, [
      el("div", { class: "bar" }, bar), pct,
      el("div", { class: "actions" }, [pauseBtn, resumeBtn, retryBtn, retryUnk, exportLink])
    ]);

    var statusSel = el("select", {}, ["", "pending", "sending", "sent", "failed", "unknown", "invalid"].map(function (s) {
      return el("option", { value: s, text: s || "all statuses" });
    }));
    var search = el("input", { type: "search", placeholder: "Search email or name" });
    var tbody = el("tbody");
    var info = el("span");
    var prev = el("button", { class: "secondary", text: "Prev", onclick: function () { offset = Math.max(0, offset - PAGE); load(); } });
    var next = el("button", { class: "secondary", text: "Next", onclick: function () { offset += PAGE; load(); } });
    var tableCard = el("div", { class: "card tile t-table" }, [
      el("h2", { text: "Recipients" }),
      el("div", { class: "toolbar" }, [statusSel, search]),
      el("div", { class: "scroll" }, el("table", {}, [
        el("thead", {}, el("tr", {}, ["#", "Email", "Name", "Certificate", "Status", "Detail"].map(function (h) { return el("th", { text: h }); }))),
        tbody
      ])),
      el("div", { class: "pager" }, [prev, next, info])
    ]);
    // counters are direct grid children (CSS display:contents) so each is its own bento tile
    root.appendChild(el("div", { class: "bento b-dash" }, [headTile, progTile, counters, tableCard, resumeBox]));

    statusSel.addEventListener("change", function () { filter = statusSel.value; offset = 0; load(); });
    var searchTimer = null;
    search.addEventListener("input", function () {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(function () { query = search.value.trim(); offset = 0; load(); }, 300);
    });

    function applyState(st, lastError) {
      state = st;
      stateBadge.className = "badge " + st; stateBadge.textContent = st;
      errBox.className = lastError ? "msg err" : ""; errBox.textContent = lastError || "";
      var running = st === "running";
      pauseBtn.disabled = !running;
      resumeBtn.style.display = ["paused", "stopped_error"].indexOf(st) >= 0 ? "" : "none";
      pauseBtn.style.display = running ? "" : "none";
      if (running) resumeBox.textContent = "";
    }

    function applyCounts(c) {
      Object.keys(counterBoxes).forEach(function (k) { counterBoxes[k].textContent = String(c[k] || 0); });
      bar.style.width = (c.progress || 0) + "%";
      pct.textContent = (c.progress || 0) + "% processed" + (c.sending ? " · sending " + c.sending : "");
      retryBtn.disabled = !c.failed;
      retryUnk.disabled = !c.unknown;
      if (c.state) applyState(c.state, errBox.textContent || null);
    }

    function rowFor(r) {
      var tr = el("tr", {}, [
        el("td", { text: r.row_number !== undefined ? String(r.row_number) : "" }),
        el("td", { text: r.email }), el("td", { text: r.name || "" }), el("td", { text: r.certificate_file || "" }),
        el("td", {}, CD.badge(r.status)), el("td", { class: "small", text: r.error || "" })
      ]);
      return tr;
    }

    function load() {
      var qs = "?limit=" + PAGE + "&offset=" + offset + (filter ? "&status=" + encodeURIComponent(filter) : "") + (query ? "&q=" + encodeURIComponent(query) : "");
      CD.api("GET", "/campaigns/" + id + "/recipients" + qs).then(function (p) {
        if (closed) return;
        tbody.textContent = ""; rows = {}; total = p.total;
        p.items.forEach(function (r) { var tr = rowFor(r); rows[r.id] = tr; tbody.appendChild(tr); });
        if (!p.items.length) tbody.appendChild(el("tr", {}, el("td", { colspan: 6, class: "small", text: "No recipients match." })));
        info.textContent = p.total ? (p.offset + 1) + "–" + (p.offset + p.items.length) + " of " + p.total : "0 results";
        prev.disabled = offset === 0; next.disabled = offset + PAGE >= p.total;
      }).catch(function (e) { CD.toast(e.message); });
    }

    function scheduleReload() {
      if (reloadTimer) return;
      reloadTimer = setTimeout(function () { reloadTimer = null; load(); }, 600);
    }

    function onRecipient(d) {
      var tr = rows[d.id];
      if (tr && !filter) {
        // in-place update (cells: status, detail)
        tr.children[4].textContent = ""; tr.children[4].appendChild(CD.badge(d.status));
        tr.children[5].textContent = d.error || "";
      } else if (tr || filter === d.status || (!filter && offset === 0)) {
        scheduleReload(); // status filter, or row not on this page yet
      }
    }

    function connect() {
      es = new EventSource("/api/campaigns/" + id + "/events");
      es.onopen = function () { live.textContent = "live"; live.className = "live on"; };
      es.onerror = function () { live.textContent = "reconnecting…"; live.className = "live"; };
      es.addEventListener("campaign_state", function (e) { var d = JSON.parse(e.data); applyState(d.state, d.last_error); });
      es.addEventListener("counts", function (e) { applyCounts(JSON.parse(e.data)); });
      es.addEventListener("recipient", function (e) { onRecipient(JSON.parse(e.data)); });
      es.addEventListener("heartbeat", function () {});
    }

    function act(action) {
      CD.api("POST", "/campaigns/" + id + "/" + action).then(function (c) {
        applyState(c.state, c.last_error); CD.toast("Campaign " + c.state);
      }).catch(function (e) { CD.toast(e.message); });
    }

    function retry(which) {
      CD.api("POST", "/campaigns/" + id + "/retry?statuses=" + which).then(function (r) {
        CD.toast(r.requeued + " recipient(s) queued. Press Resume to send.");
        applyState(r.state, null); load();
      }).catch(function (e) { CD.toast(e.message); });
    }

    function showResume() {
      resumeBox.textContent = "";
      var smtp = CD.smtpForm(1);
      var out = el("div");
      var go = el("button", { text: "Resume sending" });
      go.addEventListener("click", function () {
        var v = smtp.values();
        if (!v.host || !v.port || !v.from_address) { out.className = "msg err"; out.textContent = "Host, port and from address are required."; return; }
        go.disabled = true;
        CD.api("POST", "/campaigns/" + id + "/resume", v).then(function (c) {
          applyState(c.state, c.last_error);
        }).catch(function (e) { out.className = "msg err"; out.textContent = e.message; go.disabled = false; });
      });
      var cancel = el("button", { class: "secondary", text: "Cancel", onclick: function () { resumeBox.textContent = ""; } });
      resumeBox.appendChild(el("div", { class: "modal-back" }, el("div", { class: "card modal" }, [
        el("h2", { text: "SMTP settings to resume" }),
        el("p", { class: "small", text: "Passwords are never stored, so enter them again." }),
        smtp.root, out, el("div", { class: "actions" }, [go, cancel])
      ])));
    }

    CD.api("GET", "/campaigns/" + id).then(function (c) {
      title.textContent = c.name;
      applyState(c.state, c.last_error);
      connect(); load();
    }).catch(function (e) { errBox.className = "msg err"; errBox.textContent = e.message; });

    return function () {
      closed = true;
      if (es) es.close();
      clearTimeout(reloadTimer); clearTimeout(searchTimer);
    };
  });
})();
