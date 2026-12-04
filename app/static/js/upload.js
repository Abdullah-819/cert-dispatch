/* Screen 1: create + validate a campaign, then enter SMTP details and start. Plus History. */
(function () {
  var el = CD.el;

  CD.view("upload", function (root) {
    var name = el("input", { placeholder: "e.g. Workshop June 2026", maxlength: 200 });
    var subject = el("input", { placeholder: "Your certificate", maxlength: 998 });
    var body = el("textarea", { placeholder: "Dear {name},\n\nCongratulations! Your certificate is attached." });
    var csv = el("input", { type: "file", accept: ".csv,text/csv" });
    var certs = el("input", { type: "file", multiple: "multiple" });
    var zip = el("input", { type: "file", accept: ".zip" });
    var msg = el("div");
    var submit = el("button", { type: "submit", text: "Upload & validate" });

    function tile(cls, kids) { return el("section", { class: "card tile " + cls }, kids); }
    function head(num, title) { return el("div", { class: "sec-h" }, [el("span", { class: "num", text: num }), el("h2", { text: title })]); }
    // The form itself is the bento grid; every tile is a direct grid child.
    var form = el("form", { class: "bento b-upload" }, [
      tile("t-msg", [
        head("1", "The message"),
        el("div", { class: "row" }, [
          el("div", {}, [el("label", { text: "Campaign name" }), name]),
          el("div", {}, [el("label", { text: "Email subject" }), subject])
        ]),
        el("label", { text: "Email body" }), body,
        el("div", { class: "hint", text: "{name} is replaced with each recipient's name. Nothing else is substituted." })
      ]),
      tile("t-csv", [
        head("2", "Recipients"),
        el("label", { text: "CSV with columns: email, certificate, name" }), csv,
        el("div", { class: "hint", text: "One row per person. Invalid rows are skipped and reported." })
      ]),
      tile("t-certs", [
        head("3", "Certificates"),
        el("label", { text: "Certificate files" }), certs,
        el("label", { text: "…or one ZIP" }), zip
      ]),
      tile("t-how", [
        el("span", { class: "sticker", text: "HOW IT WORKS" }),
        el("ol", {}, [
          el("li", { text: "Fill in message and files." }),
          el("li", { text: "Review validation. Nothing is sent yet." }),
          el("li", { text: "Enter SMTP and test it." }),
          el("li", { text: "Start and watch live." })
        ])
      ]),
      tile("t-safe hero", [
        el("h2", { text: "Safe by design" }),
        el("p", { class: "small", text: "One email per person with their own certificate. Your SMTP password stays in memory and is never saved. After a crash, uncertain rows become unknown and are never re-sent automatically." })
      ]),
      tile("t-go", [msg, el("div", { class: "actions" }, [submit]), el("div", { class: "small", text: "Validation only. Nothing is sent in this step." })])
    ]);
    root.appendChild(form);

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      msg.className = ""; msg.textContent = "";
      if (!csv.files.length) return showErr("Choose a recipients CSV.");
      if (!certs.files.length && !zip.files.length) return showErr("Add certificate files or a ZIP.");
      var fd = new FormData();
      fd.append("name", name.value.trim());
      fd.append("subject", subject.value.trim());
      fd.append("body", body.value);
      fd.append("csv", csv.files[0]);
      [].forEach.call(certs.files, function (f) { fd.append("certificates", f); });
      if (zip.files.length) fd.append("zip", zip.files[0]);
      submit.disabled = true; submit.textContent = "Validating…";
      CD.api("POST", "/campaigns", fd).then(function (res) {
        showSummary(res);
      }).catch(function (err) {
        showErr(err.message); submit.disabled = false; submit.textContent = "Upload & validate";
      });
    });

    function showErr(t) { msg.className = "msg err"; msg.textContent = t; }

    function showSummary(res) {
      var s = res.summary;
      root.textContent = "";
      var reasons = Object.keys(s.reasons || {}).map(function (k) { return el("li", { text: s.reasons[k] + " × " + k }); });
      var summary = el("div", { class: "card tile t-sum" }, [
        el("h1", { text: "Validation result" }),
        el("div", { class: "counters" }, [
          counter("Total rows", s.total, ""), counter("Ready to send", s.ready, "sent"), counter("Invalid (skipped)", s.invalid, "invalid")
        ]),
        reasons.length ? el("ul", { class: "plain" }, reasons) : null,
        s.invalid ? el("p", {}, [el("a", { class: "small", href: "/api/campaigns/" + res.campaign_id + "/export?status=invalid", text: "Download invalid rows (CSV)" })]) : null,
        s.warnings ? el("div", { class: "msg warn", text: s.warnings + " certificate file(s) are shared by several recipients. Check this is intended." }) : null
      ]);
      var step2 = el("div", { class: "bento b-step2" }, [summary]);
      root.appendChild(step2);
      if (!s.ready) {
        summary.appendChild(el("div", { class: "msg err", text: "No valid recipients. Fix the CSV and start a new campaign." }));
        return;
      }
      var smtp = CD.smtpForm(1);
      var out = el("div");
      var test = el("button", { type: "button", class: "secondary", text: "Test connection" });
      var start = el("button", { type: "button", text: "Start sending " + s.ready + " email" + (s.ready === 1 ? "" : "s") });
      function check() {
        var v = smtp.values();
        if (!v.host || !v.port || !v.from_address) { out.className = "msg err"; out.textContent = "Host, port and from address are required."; return null; }
        return v;
      }
      test.addEventListener("click", function () {
        var v = check(); if (!v) return;
        test.disabled = true; out.className = "msg warn"; out.textContent = "Connecting…";
        CD.api("POST", "/campaigns/" + res.campaign_id + "/test-smtp", v).then(function (r) {
          out.className = "msg " + (r.ok ? "ok" : "err");
          out.textContent = r.ok ? "Connection and login OK. Nothing was sent." : r.error;
        }).catch(function (e) { out.className = "msg err"; out.textContent = e.message; })
          .then(function () { test.disabled = false; });
      });
      start.addEventListener("click", function () {
        var v = check(); if (!v) return;
        if (!window.confirm("Send " + s.ready + " email(s) now? This cannot be undone.")) return;
        start.disabled = test.disabled = true;
        CD.api("POST", "/campaigns/" + res.campaign_id + "/start", v).then(function () {
          CD.go("#/c/" + res.campaign_id);
        }).catch(function (e) {
          out.className = "msg err"; out.textContent = e.message; start.disabled = test.disabled = false;
        });
      });
      step2.appendChild(el("div", { class: "card tile t-smtp" }, [
        el("h1", { text: "SMTP settings" }), smtp.root, out,
        el("div", { class: "actions" }, [test, start]),
        el("p", { class: "small", text: "\"Sent\" means the SMTP server accepted the message, not that it reached the inbox." })
      ]));
    }

    function counter(label, n, cls) {
      return el("div", { class: "counter " + cls }, [el("b", { text: String(n) }), el("span", { text: label })]);
    }
  });

  CD.view("history", function (root) {
    var tbody = el("tbody");
    var msg = el("div");
    root.appendChild(el("div", { class: "card" }, [
      el("h1", { text: "Campaign history" }), msg,
      el("table", {}, [el("thead", {}, el("tr", {}, ["Name", "State", "Sent / Total", "Created"].map(function (h) { return el("th", { text: h }); }))), tbody])
    ]));
    CD.api("GET", "/campaigns").then(function (list) {
      if (!list.length) { msg.textContent = "No campaigns yet."; msg.className = "small"; }
      list.forEach(function (c) {
        tbody.appendChild(el("tr", {}, [
          el("td", {}, el("a", { href: "#/c/" + c.id, text: c.name })),
          el("td", {}, CD.badge(c.state)),
          el("td", { text: c.counts.sent + " / " + c.counts.total }),
          el("td", { text: CD.fmtTime(c.created_at) })
        ]));
      });
    }).catch(function (e) { msg.className = "msg err"; msg.textContent = e.message; });
  });
})();
