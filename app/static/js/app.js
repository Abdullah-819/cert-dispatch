/* Shared helpers + tiny hash router. Every dynamic value goes in via textContent (no innerHTML),
   so recipient data can never inject markup. */
var CD = (function () {
  var views = {};
  var cleanup = null;

  function el(tag, attrs, children) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") n.textContent = attrs[k];
      else if (k === "class") n.className = attrs[k];
      else if (k.slice(0, 2) === "on") n.addEventListener(k.slice(2), attrs[k]);
      else if (attrs[k] !== null && attrs[k] !== undefined && attrs[k] !== false) n.setAttribute(k, attrs[k]);
    });
    [].concat(children || []).forEach(function (c) {
      if (c !== null && c !== undefined) n.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return n;
  }

  function errorText(body, status) {
    var d = body && body.detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d)) return d.map(function (e) { return (e.loc || []).slice(1).join(".") + ": " + e.msg; }).join("; ");
    return "Request failed (" + status + ")";
  }

  function api(method, path, body) {
    var opts = { method: method, headers: {} };
    if (body instanceof FormData) opts.body = body;
    else if (body !== undefined) { opts.headers["content-type"] = "application/json"; opts.body = JSON.stringify(body); }
    return fetch("/api" + path, opts).then(function (r) {
      return r.text().then(function (t) {
        var data = null;
        try { data = t ? JSON.parse(t) : null; } catch (e) { data = null; }
        if (!r.ok) throw new Error(errorText(data, r.status));
        return data;
      });
    });
  }

  function toast(text) {
    var box = document.getElementById("toast");
    var n = el("div", { text: text });
    box.appendChild(n);
    setTimeout(function () { n.remove(); }, 4500);
  }

  function badge(status) { return el("span", { class: "badge " + status, text: status }); }
  function fmtTime(iso) { return iso ? new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z").toLocaleString() : ""; }

  /* SMTP form shared by Start and Resume. The password lives only in this input / in memory. */
  function smtpForm(defaultDelay) {
    var f = {};
    function field(label, name, attrs, hint) {
      f[name] = el("input", Object.assign({ name: name }, attrs));
      return el("div", {}, [el("label", { text: label }), f[name], hint ? el("div", { class: "hint", text: hint }) : null]);
    }
    f.security = el("select", { name: "security" }, [
      el("option", { value: "starttls", text: "STARTTLS (port 587)" }),
      el("option", { value: "ssl", text: "SSL/TLS (port 465)" }),
      el("option", { value: "none", text: "None (local test server only)" })
    ]);
    f.security.addEventListener("change", function () {
      f.port.value = { starttls: 587, ssl: 465, none: 1025 }[f.security.value];
    });
    var root = el("div", {}, [
      el("div", { class: "row" }, [
        field("SMTP host", "host", { placeholder: "smtp.gmail.com", autocomplete: "off" }),
        field("Port", "port", { type: "number", value: "587", min: 1, max: 65535 }),
        el("div", {}, [el("label", { text: "Security" }), f.security])
      ]),
      el("div", { class: "row" }, [
        field("Username", "username", { autocomplete: "off" }),
        field("Password / app password", "password", { type: "password", autocomplete: "new-password" },
          "Kept in memory only; never saved to disk or the database.")
      ]),
      el("div", { class: "row" }, [
        field("From address", "from_address", { type: "email" }),
        field("From name (optional)", "from_name", {}),
        field("Delay between emails (s)", "delay_seconds", { type: "number", min: 0, step: "0.5", value: String(defaultDelay === undefined ? 1 : defaultDelay) })
      ])
    ]);
    function values() {
      return {
        host: f.host.value.trim(), port: parseInt(f.port.value, 10) || 0, security: f.security.value,
        username: f.username.value.trim(), password: f.password.value,
        from_address: f.from_address.value.trim(), from_name: f.from_name.value.trim(),
        delay_seconds: f.delay_seconds.value === "" ? null : parseFloat(f.delay_seconds.value)
      };
    }
    return { root: root, values: values };
  }

  function view(name, fn) { views[name] = fn; }
  function go(hash) { location.hash = hash; }

  function route() {
    if (cleanup) { cleanup(); cleanup = null; }
    var h = location.hash.replace(/^#\/?/, "");
    var parts = h.split("/");
    var root = document.getElementById("view");
    root.textContent = "";
    var fn = parts[0] === "c" && parts[1] ? views.dashboard : parts[0] === "history" ? views.history : views.upload;
    cleanup = fn(root, parts[1]) || null;
  }

  function start() { window.addEventListener("hashchange", route); route(); }

  return { el: el, api: api, toast: toast, badge: badge, fmtTime: fmtTime, smtpForm: smtpForm, view: view, go: go, start: start };
})();
