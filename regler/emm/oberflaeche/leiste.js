// Hinweisleiste am oberen Rand jeder Seite (Release-Plan R1.8). Zeigt nur dann etwas, wenn es etwas zu melden gibt.
(function () {
  var LEISTE = null;
  function el(tag, text, cls) { var e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; }
  function post(url, daten) {
    return fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(daten || {}) }).then(function (r) { return r.json(); });
  }
  function stil() {
    var s = document.createElement("style");
    s.textContent = "#emm-leiste{display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;padding:8px 14px;font-size:.92rem;border-bottom:1px solid var(--linie,#e1e6ed);background:var(--karte,#fff);color:inherit}" +
      "#emm-leiste.info{border-left:6px solid var(--haus,#3b82f6)}#emm-leiste.warn{border-left:6px solid #d97706}#emm-leiste.fehler{border-left:6px solid var(--warn,#dc2626)}" +
      "#emm-leiste .t{flex:1 1 20em}#emm-leiste button,#emm-leiste a{font:inherit;padding:3px 10px;border:1px solid var(--linie,#e1e6ed);border-radius:8px;background:transparent;color:inherit;cursor:pointer;text-decoration:none}" +
      "#emm-leiste .haupt{border-color:var(--haus,#3b82f6);color:var(--haus,#3b82f6)}";
    document.head.appendChild(s);
  }
  function zeichne(h, gesperrt) {
    if (!h) { if (LEISTE) { LEISTE.remove(); LEISTE = null; } return; }
    if (!LEISTE) { stil(); LEISTE = document.createElement("div"); LEISTE.id = "emm-leiste"; LEISTE.setAttribute("role", "status"); document.body.insertBefore(LEISTE, document.body.firstChild); }
    LEISTE.className = h.stufe;
    LEISTE.textContent = "";
    LEISTE.appendChild(el("span", h.text, "t"));
    var meldung = el("span", "", "t"); meldung.style.display = "none";
    function knopf(text, klasse, tun) { var b = el("button", text, klasse); b.type = "button"; b.onclick = tun; LEISTE.appendChild(b); return b; }
    (h.aktionen || []).forEach(function (a) {
      if (a === "einspielen") knopf(gesperrt ? "Jetzt einspielen (gesperrt: " + gesperrt + ")" : "Jetzt einspielen", "haupt", function () {
        if (!confirm("Version " + h.version + " jetzt einspielen? Die Dienste werden dabei kurz neu gestartet.")) return;
        post("/api/aktualisierung/anfordern", { art: "einspielen" }).then(function (r) { meldung.style.display = ""; meldung.textContent = r.fehler || "Angefordert."; LEISTE.appendChild(meldung); if (!r.fehler) setTimeout(laden, 3000); });
      });
      if (a === "erinnern") knopf("Später erinnern", "", function () { post("/api/aktualisierung/erinnern", { stunden: 24 }).then(laden); });
      if (a === "quittieren") knopf("Verstanden", "", function () { post("/api/aktualisierung/quittieren").then(laden); });
      if (a === "einstellungen" && location.pathname !== "/einstellungen") { var l = el("a", "Einzelheiten"); l.href = "/einstellungen#aktualisierung"; LEISTE.appendChild(l); }
    });
  }
  // Zweiter Hinweis: Lastautomatik ist aus, hier steht, was sie getan hätte (nur ein Hinweis, der Browser merkt sich das Wegklicken je Ereignis).
  var LASTLEISTE = null;
  function lastZeichne(h) {
    var quittiert = 0;
    try { quittiert = parseFloat(localStorage.getItem("emm-lasthinweis-quittiert") || "0"); } catch (e) { }
    if (!h || h.t <= quittiert) { if (LASTLEISTE) { LASTLEISTE.remove(); LASTLEISTE = null; } return; }
    if (!LASTLEISTE) {
      stil(); LASTLEISTE = document.createElement("div"); LASTLEISTE.id = "emm-lastleiste"; LASTLEISTE.className = "info"; LASTLEISTE.setAttribute("role", "status");
      LASTLEISTE.style.cssText = "display:flex;gap:8px 14px;align-items:center;padding:8px 14px;font-size:.92rem;border-bottom:1px solid var(--linie,#e1e6ed);border-left:6px solid var(--haus,#3b82f6);background:var(--karte,#fff)";
      document.body.insertBefore(LASTLEISTE, document.body.firstChild);
    }
    LASTLEISTE.textContent = "";
    LASTLEISTE.appendChild(el("span", h.text, "t")).style.flex = "1 1 20em";
    var b = el("button", "Verstanden"); b.type = "button"; b.style.cssText = "font:inherit;padding:3px 10px;border:1px solid var(--linie,#e1e6ed);border-radius:8px;background:transparent;color:inherit;cursor:pointer";
    b.onclick = function () { try { localStorage.setItem("emm-lasthinweis-quittiert", String(h.t)); } catch (e) { } lastZeichne(null); };
    LASTLEISTE.appendChild(b);
    if (location.pathname !== "/einstellungen" && !document.documentElement.classList.contains("emm-gast")) { var l = el("a", "Einstellungen"); l.href = "/einstellungen#lasten"; l.style.cssText = "font:inherit;color:inherit"; LASTLEISTE.appendChild(l); }
  }
  function lastLaden() {
    fetch("/api/lasthinweis", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (d) { lastZeichne(d.hinweis); }).catch(function () { });
  }
  // Dritter Hinweis: Netzbegrenzung (Störungen, Probe, abgeschaltete Geräte)
  var NETZ = null;
  function netzZeichne(liste) {
    if (NETZ) { NETZ.remove(); NETZ = null; }
    if (!liste || !liste.length) return;
    NETZ = el("div"); NETZ.id = "emm-netzleiste"; NETZ.setAttribute("role", "status");
    liste.forEach(function (m) {
      var p = el("div", m.text);
      p.style.cssText = "padding:8px 14px;font-size:.92rem;border-bottom:1px solid var(--linie,#e1e6ed);background:var(--karte,#fff);color:inherit;border-left:6px solid " +
        (m.stufe === "stoerung" ? "var(--warn,#dc2626)" : "#d97706");
      if (m.vollladen && !document.documentElement.classList.contains("emm-gast")) {   // Laden nur für Angemeldete
        var knopf = function (text, daten, frage) {
          var b = el("button", text); b.type = "button";
          b.style.cssText = "margin-left:12px;font:inherit;padding:3px 10px;border:1px solid var(--haus,#3b82f6);color:var(--haus,#3b82f6);border-radius:8px;background:transparent;cursor:pointer";
          b.onclick = function () {
            if (frage && !confirm(frage)) return;
            b.disabled = true;
            post("/api/einstellungen/akkupflege/jetzt", daten).then(function (r) { if (r.fehler) alert(r.fehler); netzLaden(); });
          };
          p.appendChild(b);
        };
        if (m.vollladen === "start") {
          if (m.sonne) knopf("Über die Sonne (1 Woche)", { an: true, art: "sonne" }, "Eine Woche lang nicht entladen, nur die Sonne lädt. Ist der Akku dann nicht voll, lädt EMM aus dem Netz. Starten?");
          knopf("Direkt vollladen", { an: true, art: "netz" }, "Den Akku jetzt ganz vollladen? Dafür wird auch Strom aus dem Netz genommen, das kann viele Stunden dauern.");
        } else knopf("Vollladen beenden", { an: false });
      }
      NETZ.appendChild(p);
    });
    document.body.insertBefore(NETZ, document.body.firstChild);
  }
  function netzLaden() {
    fetch("/api/stoerungen", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (d) { netzZeichne(d.meldungen); }).catch(function () { });
  }
  function laden() {
    if (document.documentElement.classList.contains("emm-gast")) return;          // Aktualisierungen gehen nur Angemeldete etwas an
    fetch("/api/aktualisierung", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (d) { zeichne(d.hinweis, d.gesperrt); }).catch(function () { });
  }
  // ---- Anmeldung: Link im Menü; solange das Standardpasswort gilt, ein Hinweis darauf ----
  function anmeldungZeigen(d) {
    var menue = document.querySelector("nav.menue");
    if (!menue || d.aus) return;                  // Passwortschutz bewusst abgeschaltet: kein Link, kein Hinweis
    var a = el("a", d.angemeldet ? "Abmelden" : "Anmelden");
    a.href = "/anmelden?weiter=" + (location.pathname.slice(1) || "einstellungen");
    a.style.marginLeft = "auto";
    if (d.angemeldet) a.onclick = function (e) { e.preventDefault(); post("/api/abmelden").then(function () { location.href = "/"; }); };
    menue.appendChild(a);
    if (d.standard && location.pathname === "/einstellungen") {
      var h = el("p", "Es gilt noch das Standardpasswort. Ändern unter „System“, „Anmeldung“.");
      h.style.cssText = "margin:0 0 12px;padding:8px 12px;border-left:6px solid var(--warn,#b42318)";
      menue.parentNode.insertBefore(h, menue.nextSibling);
    }
  }
  fetch("/api/anmeldung", { cache: "no-store" }).then(function (r) { return r.json(); }).then(anmeldungZeigen).catch(function () { });
  window.emmLeisteNeuLaden = function () { laden(); netzLaden(); };
  netzLaden();
  setInterval(netzLaden, 15000);
  laden();
  lastLaden();
  setInterval(laden, 60000);
  setInterval(lastLaden, 60000);
})();
