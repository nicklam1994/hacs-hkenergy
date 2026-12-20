// ==UserScript==
// @name         CLP → Home Assistant token sync
// @namespace    hk-energy-clp-token-sync
// @version      2.0
// @description  After you sign in at clp.com.hk, push the localStorage act/rct pair to your Home Assistant hk_energy webhook, so the CLP config entry gets fresh tokens without F12 or copy/paste. Shows a small badge so you can see it running.
// @match        https://www.clp.com.hk/*
// @match        https://clp.com.hk/*
// @run-at       document-idle
// @grant        GM_xmlhttpRequest
// @connect      *
// ==/UserScript==

// ── fill these two in ────────────────────────────────────────────────────────
// HA_URL      how THIS browser reaches Home Assistant: http://<lan-ip>:8123,
//             http://homeassistant.local:8123, or your https URL.
// WEBHOOK_ID  the path segment printed in the HA log on startup:
//                 CLP token webhook listening: /api/webhook/<WEBHOOK_ID>
//             (see docs/CLP_TOKEN_SYNC.md for how to find/compute it)
const CONFIG = {
  HA_URL: "http://YOUR-HA-HOST:8123",
  WEBHOOK_ID: "YOUR_WEBHOOK_ID",
};
// ─────────────────────────────────────────────────────────────────────────────

(function () {
  "use strict";
  const SENT_KEY = "ha_clp_sent";

  function configured() {
    return (
      CONFIG.HA_URL &&
      CONFIG.WEBHOOK_ID &&
      !CONFIG.HA_URL.includes("YOUR-HA-HOST") &&
      !CONFIG.WEBHOOK_ID.includes("YOUR_WEBHOOK_ID")
    );
  }
  function webhookUrl() {
    return CONFIG.HA_URL.replace(/\/+$/, "") + "/api/webhook/" + CONFIG.WEBHOOK_ID;
  }

  // A visible badge: "nothing happened" is indistinguishable from "the script is
  // not running at all", so state must be on screen, not only in the console.
  let badge = null;
  function show(text, colour) {
    if (!document.body) return;
    if (!badge) {
      badge = document.createElement("div");
      badge.style.cssText =
        "position:fixed;bottom:14px;right:14px;z-index:2147483647;" +
        "padding:8px 12px;border-radius:8px;font:600 13px/1.4 system-ui,sans-serif;" +
        "color:#fff;box-shadow:0 2px 10px rgba(0,0,0,.35);max-width:320px;" +
        "cursor:pointer;";
      badge.title = "Click to hide";
      badge.addEventListener("click", function () { badge.remove(); badge = null; });
      document.body.appendChild(badge);
    }
    badge.style.background = colour;
    badge.textContent = "hk_energy: " + text;
  }

  function push() {
    if (!configured()) {
      show("edit CONFIG at the top of this script", "#b91c1c");
      return;
    }
    const act = localStorage.getItem("act");
    const rct = localStorage.getItem("rct");
    if (!act || !rct) {
      show("no CLP token in localStorage (signed in?)", "#6b7280");
      return;
    }
    const sig = act.slice(0, 32) + "|" + rct.slice(0, 32);
    if (localStorage.getItem(SENT_KEY) === sig) {
      show("synced ✓", "#15803d");
      return;
    }
    show("token found, pushing…", "#0369a1");

    // GM_xmlhttpRequest, not fetch: this page is https and the webhook is often a
    // LAN http URL, which the browser blocks as mixed content. A userscript
    // request is issued by the extension, so neither mixed-content nor CORS
    // applies, and the status code can be read.
    GM_xmlhttpRequest({
      method: "POST",
      url: webhookUrl(),
      headers: { "Content-Type": "text/plain" },
      data: JSON.stringify({ act: act, rct: rct }),
      onload: function (resp) {
        if (resp.status === 200) {
          localStorage.setItem(SENT_KEY, sig);
          console.log("[hk_energy] CLP tokens accepted by Home Assistant");
          show("synced ✓", "#15803d");
        } else {
          console.warn("[hk_energy] HA rejected the push:", resp.status, resp.responseText);
          show("HA rejected: " + resp.status + " " + (resp.responseText || ""), "#b91c1c");
        }
      },
      onerror: function (err) {
        console.warn("[hk_energy] push failed", err);
        show("push failed (network?)", "#b91c1c");
      },
    });
  }

  console.log("[hk_energy] userscript 2.0 loaded on " + location.href);
  show(configured() ? "loaded" : "edit CONFIG first", configured() ? "#6b7280" : "#b91c1c");

  // The site is an SPA: tokens appear after the login redirect, without a page
  // load. Poll cheaply and also on focus.
  push();
  setInterval(push, 2000);
  window.addEventListener("focus", push);
})();
