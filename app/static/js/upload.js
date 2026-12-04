/* Screen 1: create + validate a campaign, then enter SMTP details and start. Plus History. */
(function () {
  var el = CD.el;

  CD.view("upload", function (root) {
    var name = el("input", { placeholder: "e.g. Workshop June 2026", maxlength: 200 });
    var subject = el("input", { placeholder: "Your certificate", maxlength: 998 });
    var body = el("textarea", { placeholder: "Dear {name},\n\nCongratulations! Your certificate is attached." });
    var extra = el("textarea", { class: "extra", rows: 3, placeholder: "sara@example.com, sara.pdf, Sara Ali" + String.fromCharCode(10) + "omar@example.com, omar.pdf, Omar" });
    var csv = el("input", { type: "file", accept: ".csv,text/csv" });
    var certs = el("input", { type: "file", multiple: "multiple" });
    var folder = el("input", { type: "file", webkitdirectory: "", directory: "", multiple: "multiple" });
    var folderInfo = el("div", { class: "hint" });
    var EXT = ["pdf", "png", "jpg", "jpeg"];
    var folderFiles = [];
    function usable(f) { // skip hidden/system files and anything that is not a certificate type
      var n = f.name; var ext = n.indexOf(".") >= 0 ? n.split(".").pop().toLowerCase() : "";
      return n.charAt(0) !== "." && EXT.indexOf(ext) >= 0;
    }
    folder.addEventListener("change", function () {
      var all = [].slice.call(folder.files);
      folderFiles = all.filter(usable);
      var seen = {}, dup = 0, bytes = 0;
      folderFiles.forEach(function (f) { var k = f.name.toLowerCase(); if (seen[k]) dup++; seen[k] = 1; bytes += f.size; });
      var mb = (bytes / 1048576).toFixed(1);
      folderInfo.className = "hint";
      folderInfo.textContent = folderFiles.length + " certificate file(s) found (" + mb + " MB)" +
        (all.length - folderFiles.length ? ", " + (all.length - folderFiles.length) + " other file(s) ignored" : "") +
        (dup ? ". Warning: " + dup + " duplicate file name(s); only the first of each is used" : "") +
        (bytes > 100 * 1048576 ? ". Warning: over the 100 MB upload limit; use fewer files or raise MAX_UPLOAD_MB" : "") + ".";
    });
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
        el("label", { text: "CSV with columns: email, certificate, name (optional if you add people below)" }), csv,
        el("label", { text: "Add more recipients by hand (optional)" }), extra,
        el("div", { class: "hint", text: "One per line: email, certificate file name, name. Example: sara@example.com, sara.pdf, Sara Ali. Checked exactly like CSV rows." })
      ]),
      tile("t-certs", [
        head("3", "Certificates"),
        el("label", { text: "Pick the whole folder of certificates" }), folder, folderInfo,
        el("div", { class: "hint", text: "Files are matched to recipients by the file name in the CSV (case-insensitive). Subfolders are included." }),
        el("details", { class: "more" }, [
          el("summary", { text: "Or choose individual files / a ZIP" }),
          el("label", { text: "Certificate files" }), certs,
          el("label", { text: "One ZIP of certificates" }), zip
        ])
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
      if (!csv.files.length && !extra.value.trim()) return showErr("Choose a recipients CSV or add recipients by hand.");
      if (!folderFiles.length && !certs.files.length && !zip.files.length) return showErr("Choose a certificates folder, files or a ZIP.");
      var fd = new FormData();
      fd.append("name", name.value.trim());
      fd.append("subject", subject.value.trim());
      fd.append("body", body.value);
      if (csv.files.length) fd.append("csv", csv.files[0]);
      fd.append("extra_recipients", extra.value);
      folderFiles.forEach(function (f) { fd.append("certificates", f, f.name); });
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
