// ==UserScript==
// @name         CLP → Home Assistant token sync
// @namespace    nicklam1994/hk_energy
// @version      1.3
// @description  After you sign in at clp.com.hk, push the localStorage act/rct pair to the hk_energy webhook so Home Assistant picks it up without F12 or copy/paste. Shows a small badge so you can see it is running.
// @match        https://www.clp.com.hk/*
// @match        https://clp.com.hk/*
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
    const act = localStorage.getItem("act");
    const rct = localStorage.getItem("rct");
    if (!act || !rct) {
      show("未見 CLP token（未登入？）", "#6b7280");
      return;
    }
    const sig = act.slice(0, 32) + "|" + rct.slice(0, 32);
    if (localStorage.getItem(SENT_KEY) === sig) {
      show("已同步 ✓", "#15803d");
      return;
    }
    show("讀到 token，推送中…", "#0369a1");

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
          show("已同步 ✓", "#15803d");
        } else {
          console.warn("[hk_energy] HA rejected the push:", resp.status, resp.responseText);
          show("HA 拒絕：" + resp.status + " " + (resp.responseText || ""), "#b91c1c");
        }
      },
      onerror: function (err) {
        console.warn("[hk_energy] push failed", err);
        show("推送失敗（網絡不通？）", "#b91c1c");
      },
    });
  }

  console.log("[hk_energy] userscript 1.2 loaded on " + location.href);
  show("腳本已載入", "#6b7280");

  // The site is an SPA: tokens appear after the login redirect, without a page
  // load. Poll cheaply and also on focus.
  push();
  setInterval(push, 2000);
  window.addEventListener("focus", push);
})();
