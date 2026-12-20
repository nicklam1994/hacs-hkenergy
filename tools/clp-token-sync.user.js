// ==UserScript==
// @name         CLP → Home Assistant token sync
// @namespace    nicklam1994/hk_energy
// @version      1.1
// @description  After you sign in at clp.com.hk, push the localStorage act/rct pair to the hk_energy webhook so Home Assistant picks it up without F12 or copy/paste.
// @match        https://www.clp.com.hk/*
// @run-at       document-idle
// @grant        GM_xmlhttpRequest
// @connect      homeassistant.local
// ==/UserScript==

(function () {
  "use strict";
  // LAN webhook registered by hk_energy (custom_components/hk_energy/clp/webhook.py).
  // Derived from the CLP config entry id; it only exists on this HA instance.
  const WEBHOOK =
    "http://homeassistant.local:8123/api/webhook/hk_energy_clp_00000000000000000000000000000000";
  const SENT_KEY = "ha_clp_sent";

  function push() {
    const act = localStorage.getItem("act");
    const rct = localStorage.getItem("rct");
    if (!act || !rct) return;
    const sig = act.slice(0, 32) + "|" + rct.slice(0, 32);
    if (localStorage.getItem(SENT_KEY) === sig) return;

    // GM_xmlhttpRequest, not fetch: this page is https and the webhook is a LAN
    // http URL, which the browser blocks as mixed content. A userscript request
    // is issued by the extension, so neither mixed-content nor CORS applies.
    GM_xmlhttpRequest({
      method: "POST",
      url: WEBHOOK,
      headers: { "Content-Type": "text/plain" },
      data: JSON.stringify({ act: act, rct: rct }),
      onload: function (resp) {
        if (resp.status === 200) {
          localStorage.setItem(SENT_KEY, sig);
          console.log("[hk_energy] CLP tokens accepted by Home Assistant");
        } else {
          console.warn("[hk_energy] HA rejected the push:", resp.status, resp.responseText);
        }
      },
      onerror: function (err) {
        console.warn("[hk_energy] push failed", err);
      },
    });
  }

  // The site is an SPA: tokens appear after the login redirect, without a page
  // load. Poll cheaply and also on focus.
  push();
  setInterval(push, 2000);
  window.addEventListener("focus", push);
})();
