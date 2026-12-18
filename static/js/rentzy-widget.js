/**
 * Rentzy AI Advisor Chatbot Widget
 * Conversational image-first Lit edition
 *
 * States:
 *   CLOSED
 *   OPEN (image-first conversation)
 */

(async function () {
  "use strict";

  /* ============================================================
     PREVENT DUPLICATE INITIALIZATION
     ============================================================ */

  if (window.RentzyWidgetInitialized) {
    return;
  }

  window.RentzyWidgetInitialized = true;

  const ASSISTANT_DISPLAY_NAME = "RenzieAI";

  const scriptTag =
    document.currentScript ||
    document.querySelector('script[src*="rentzy-widget.js"]');
  const LIT_VERSION = "3.3.3";
  const litCdnUrl = `https://cdn.jsdelivr.net/gh/lit/dist@${LIT_VERSION}/all/lit-all.min.js`;
  const litLocalUrl = new URL("../vendor/lit-all.min.js", scriptTag?.src || window.location.href).href;
  let lit;
  let cdnTimeout;
  try {
    lit = await Promise.race([
      import(litCdnUrl),
      new Promise((_, reject) => {
        cdnTimeout = window.setTimeout(() => reject(new Error("Lit CDN timed out")), 3500);
      })
    ]);
  } catch (cdnError) {
    console.warn("[RentzyWidget:LitCDNUnavailable] Using local copy.", cdnError);
    try {
      lit = await import(litLocalUrl);
    } catch (localError) {
      console.error("[RentzyWidget:LitUnavailable]", localError);
      window.RentzyWidgetInitialized = false;
      return;
    }
  } finally {
    if (cdnTimeout) clearTimeout(cdnTimeout);
  }
  const { LitElement, html, nothing, unsafeHTML } = lit;

  /* ============================================================
     API ORIGIN
     ============================================================ */

  // Base URL for static assets (CSS, etc.) always follows where widget JS is hosted
  let assetBaseUrl = window.location.origin;
  if (scriptTag && scriptTag.src) {
    try {
      const url = new URL(scriptTag.src, window.location.href);
      if (url.origin && url.origin !== "null") {
        assetBaseUrl = url.origin;
      }
    } catch (_) { }
  }

  // Base URL for API requests
  let apiBaseUrl = window.RENTZY_API_URL || "";
  if (!apiBaseUrl && scriptTag) {
    const customApi = scriptTag.getAttribute("data-api-url");
    if (customApi) {
      const isLocalHost = window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1";
      if (isLocalHost && customApi.includes("onrender.com")) {
        apiBaseUrl = window.location.origin;
      } else {
        apiBaseUrl = customApi.replace(/\/+$/, "");
      }
    }
  }
  if (!apiBaseUrl) {
    apiBaseUrl = assetBaseUrl || window.location.origin;
  }

  // Visual search can involve multiple external AI/search services. Keep a
  // finite client-side deadline so a stalled request cannot lock the widget.
  const VISUAL_SEARCH_TIMEOUT_MS = 5 * 60 * 1000;
  const VISUAL_SEARCH_RECOVERY_WINDOW_MS = 90 * 1000;
  const VISUAL_SEARCH_RECOVERY_POLL_MS = 3 * 1000;
  const CHAT_HISTORY_REQUEST_TIMEOUT_MS = 10 * 1000;
  const SERVER_READINESS_TIMEOUT_MS = 4 * 1000;
  const SERVER_READINESS_POLL_MS = 30 * 1000;
  const BURST_IDLE_DEBOUNCE_MS = 1200;
  const BURST_TYPING_CHECK_MS = 2500;
  const BURST_MAX_WAIT_MS = 10000;
  const BURST_MAX_MESSAGES = 4;
  const SEGMENT_PACING_MIN_MS = 500;
  const SEGMENT_PACING_MAX_MS = 850;

  /* ============================================================
     CSS INJECTION (LINK + INLINE CRITICAL FALLBACK)
     ============================================================ */

  const cssHref = `${assetBaseUrl}/static/css/rentzy-widget.css?v=7.45`;

  if (!document.querySelector(`link[data-rentzy-widget-css="true"]`) && !document.querySelector(`link[href*="rentzy-widget.css"]`)) {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = cssHref;
    link.dataset.rentzyWidgetCss = "true";
    document.head.appendChild(link);
  }

  if (!document.getElementById("rw-critical-styles")) {
    const styleEl = document.createElement("style");
    styleEl.id = "rw-critical-styles";
    styleEl.textContent = `
      #rentzy-widget-root {
        --rw-fab-size: 58px !important;
        --rw-launcher-cycle-duration: 5s;
        --rw-window-w: 440px !important;
        --rw-window-h: 670px !important;
        position: fixed !important;
        z-index: 99999 !important;
        bottom: 0 !important;
        right: 0 !important;
        pointer-events: none !important;
      }
      .rw-launcher-btn {
        position: fixed !important;
        right: 24px !important;
        bottom: 24px !important;
        width: 58px !important;
        height: 58px !important;
        border-radius: 50% !important;
        background: linear-gradient(135deg, #ef9f84 0%, #ee7c55 100%) !important;
        color: #ffffff !important;
        border: none !important;
        box-shadow: 0 8px 24px rgba(189, 89, 56, 0.24) !important;
        cursor: pointer !important;
        pointer-events: auto !important;
        display: flex !important;
        align-items: center !important;
        justify-content: center !important;
        z-index: 99999 !important;
      }
      .rw-launcher-btn .rw-mascot-icon {
        width: 43px !important;
        height: 43px !important;
        overflow: visible !important;
        flex: none !important;
      }
      .rw-launcher-btn .rw-mascot-eyes {
        transform-box: fill-box !important;
        transform-origin: center !important;
        animation: rw-mascot-blink var(--rw-launcher-cycle-duration) ease-in-out infinite !important;
      }
      .rw-launcher-btn .rw-mascot-hanger {
        animation: rw-mascot-hanger-cycle var(--rw-launcher-cycle-duration) ease-in-out infinite !important;
      }
      .rw-launcher-btn .rw-mascot-dress {
        opacity: 0;
        transform-origin: 24px 20px !important;
        animation: rw-mascot-dress-cycle var(--rw-launcher-cycle-duration) ease-in-out infinite !important;
      }
      .rw-launcher-btn::before {
        content: "" !important;
        position: absolute !important;
        inset: -6px !important;
        border-radius: 50% !important;
        border: 2px solid rgba(238, 124, 85, 0.88) !important;
        box-shadow: 0 0 0 3px rgba(239, 159, 132, 0.26), 0 0 18px 5px rgba(239, 159, 132, 0.36) !important;
        z-index: -1 !important;
        pointer-events: none !important;
        opacity: 0;
        animation: rw-launcher-halo var(--rw-launcher-cycle-duration) ease-out infinite !important;
      }
      @keyframes rw-launcher-halo {
        0%, 18%, 100% { opacity: 0; transform: scale(1); }
        24% { opacity: 1; transform: scale(1.08); }
        39% { opacity: 0; transform: scale(1.28); }
        40%, 99% { opacity: 0; transform: scale(1); }
      }
      .rw-launcher-btn:focus-visible {
        outline: 3px solid #934224 !important;
        outline-offset: 3px !important;
      }
      #rentzy-widget-root.rw-is-open .rw-launcher-btn .rw-mascot-eyes,
      #rentzy-widget-root.rw-is-open .rw-launcher-btn .rw-mascot-hanger,
      #rentzy-widget-root.rw-is-open .rw-launcher-btn .rw-mascot-dress,
      #rentzy-widget-root.rw-is-open .rw-launcher-btn::before {
        animation-play-state: paused !important;
      }
      @keyframes rw-mascot-blink {
        0%, 5%, 8%, 80%, 83%, 100% { transform: scaleY(1); }
        6.5%, 81.5% { transform: scaleY(0.12); }
      }
      @keyframes rw-mascot-hanger-cycle {
        0%, 10%, 72%, 100% { opacity: 1; }
        22%, 62% { opacity: 0; }
      }
      @keyframes rw-mascot-dress-cycle {
        0%, 10%, 73%, 100% { opacity: 0; transform: translateY(8px) scale(0.86); }
        23% { opacity: 1; transform: translateY(0) scale(1); }
        29% { opacity: 1; transform: rotate(-4deg); }
        35% { opacity: 1; transform: rotate(2deg); }
        41%, 62% { opacity: 1; transform: rotate(0deg); }
      }
      .rw-avatar--animated .rw-mascot-icon {
        transform-origin: 50% 70%;
        animation: rw-header-mascot-tilt var(--rw-launcher-cycle-duration) ease-in-out infinite;
        animation-play-state: paused;
      }
      .rw-avatar--animated .rw-mascot-eyes {
        transform-box: fill-box;
        transform-origin: center;
        animation: rw-mascot-blink var(--rw-launcher-cycle-duration) ease-in-out infinite;
        animation-play-state: paused;
      }
      #rentzy-widget-root.rw-is-open .rw-avatar--animated .rw-mascot-icon,
      #rentzy-widget-root.rw-is-open .rw-avatar--animated .rw-mascot-eyes {
        animation-play-state: running;
      }
      @keyframes rw-header-mascot-tilt {
        0%, 14%, 46%, 100% { transform: rotate(0) translateY(0); }
        21% { transform: rotate(-5deg) translateY(-1px); }
        31% { transform: rotate(4deg) translateY(-1px); }
        40% { transform: rotate(-2deg) translateY(0); }
      }
      @media (prefers-reduced-motion: reduce) {
        #rentzy-widget-root .rw-chat-window,
        .rw-launcher-btn,
        .rw-launcher-btn::before,
        .rw-launcher-btn .rw-mascot-eyes,
        .rw-launcher-btn .rw-mascot-hanger,
        .rw-launcher-btn .rw-mascot-dress,
        .rw-avatar--animated .rw-mascot-icon,
        .rw-avatar--animated .rw-mascot-eyes,
        .rw-quick-actions-panel,
        .rw-quick-action,
        .rw-quick-toggle svg,
        .rw-header-actions button.rw-is-loading svg,
        .rw-btn-spinner,
        #rentzy-widget-root .rw-launcher-tooltip,
        #rentzy-widget-root .rw-tooltip-emoji,
        #rentzy-widget-root .rw-tooltip-shimmer::before {
          animation: none !important;
          transition: none !important;
        }
        .rw-launcher-btn .rw-mascot-hanger { opacity: 1 !important; }
        .rw-launcher-btn .rw-mascot-dress { opacity: 0 !important; transform: none !important; }
        .rw-launcher-btn::before { opacity: 0.32 !important; transform: none !important; }
      }
      .rw-avatar,
      .rw-bot-icon {
        display: flex;
        align-items: center;
        justify-content: center;
        flex: none;
        border: 1px solid #ee7c55;
        border-radius: 50%;
        background: linear-gradient(135deg, #ef9f84 0%, #ee7c55 100%);
      }
      .rw-avatar { width: 31px; height: 31px; }
      .rw-bot-icon { width: 26px; height: 26px; }
      .rw-avatar .rw-mascot-icon,
      .rw-bot-icon .rw-mascot-icon {
        display: block;
        width: 100%;
        height: 100%;
        flex: none;
      }
      .rw-mascot-icon--static .rw-mascot-dress { display: none !important; }
      .rw-chat-window {
        position: fixed !important;

        /* Compact desktop panel; mobile expands to the viewport below. */
        top: auto !important;
        right: 24px !important;
        bottom: 24px !important;

        width: min(440px, calc(100vw - 48px)) !important;

        height: min(620px, calc(100dvh - 48px)) !important;
        max-height: calc(100dvh - 48px) !important;
        min-height: 0 !important;

        box-sizing: border-box !important;

        opacity: 0 !important;
        visibility: hidden !important;
        pointer-events: none !important;
        transform: translateY(12px) scale(0.98) !important;

        background: #ffffff !important;
        border-radius: 20px !important;
        box-shadow: 0 16px 48px rgba(26, 24, 23, 0.18) !important;
        z-index: 99999 !important;
        transition: opacity 180ms ease, transform 180ms ease !important;
      }

      @media (max-width: 768px) {
        .rw-chat-window {
          top: auto !important;
          right: 16px !important;
          bottom: 16px !important;
          left: auto !important;

          width: min(440px, calc(100vw - 32px)) !important;
          height: min(620px, calc(100dvh - 32px)) !important;
          max-height: calc(100dvh - 32px) !important;
        }
      }

      @media (max-width: 480px) {
        .rw-chat-window {
          top: 10px !important;
          right: 10px !important;
          bottom: 10px !important;
          left: 10px !important;

          width: auto !important;
          height: auto !important;
          max-height: none !important;
          border-radius: 16px !important;
        }

        .rw-launcher-tooltip {
          display: none !important;
        }
      }

      #rentzy-widget-root.rw-is-open .rw-chat-window {
        opacity: 1 !important;
        visibility: visible !important;
        pointer-events: auto !important;
        transform: translateY(0) scale(1) !important;
      }
      #rentzy-widget-root.rw-is-open .rw-launcher-btn {
        opacity: 0 !important;
        pointer-events: none !important;
        transform: scale(0.8) !important;
      }
      .rw-launcher-tooltip {
        position: fixed !important;
        right: 24px !important;
        bottom: calc(24px + var(--rw-fab-size) + 12px) !important;
        display: flex !important;
        align-items: center !important;
        gap: 8px !important;
        padding: 8px 12px 8px 14px !important;
        max-width: 320px !important;
        background: #ffffff !important;
        color: #2d2a29 !important;
        border: 1px solid #ef9f84 !important;
        border-radius: 20px !important;
        box-shadow: 0 10px 28px rgba(26, 24, 23, 0.14), 0 2px 8px rgba(239, 159, 132, 0.18) !important;
        font-size: 12px !important;
        font-weight: 600 !important;
        white-space: nowrap !important;
        opacity: 0 !important;
        transform: translateY(8px) scale(0.94);
        pointer-events: none !important;
        cursor: pointer !important;
        transition: opacity 220ms var(--rw-ease), transform 220ms var(--rw-ease) !important;
        z-index: 99998 !important;
      }
      .rw-launcher-tooltip::after {
        content: "" !important;
        position: absolute !important;
        bottom: -6px !important;
        right: 22px !important;
        width: 10px !important;
        height: 10px !important;
        background: #ffffff !important;
        border-right: 1px solid #ef9f84 !important;
        border-bottom: 1px solid #ef9f84 !important;
        transform: rotate(45deg) !important;
      }
      .rw-launcher-tooltip.rw-show {
        opacity: 1 !important;
        pointer-events: auto !important;
        animation: rw-tooltip-invite 2.8s ease-in-out infinite !important;
      }
      @keyframes rw-tooltip-invite {
        0%, 100% {
          transform: translateY(0) scale(1);
          box-shadow: 0 8px 24px rgba(26, 24, 23, 0.14), 0 0 12px rgba(239, 159, 132, 0.18);
          border-color: #ef9f84;
        }
        25% {
          transform: translateY(-9px) scale(1.05);
          box-shadow: 0 16px 36px rgba(26, 24, 23, 0.2), 0 0 22px rgba(239, 159, 132, 0.3);
          border-color: #ee7c55;
        }
        50% {
          transform: translateY(-3px) scale(1.02);
          box-shadow: 0 10px 26px rgba(26, 24, 23, 0.16), 0 0 14px rgba(239, 159, 132, 0.22);
          border-color: #ef9f84;
        }
        70% {
          transform: translateY(-7px) scale(1.04);
          box-shadow: 0 14px 32px rgba(26, 24, 23, 0.18), 0 0 18px rgba(239, 159, 132, 0.28);
          border-color: #ee7c55;
        }
      }
      .rw-launcher-tooltip:hover {
        animation-play-state: paused !important;
        border-color: #ee7c55 !important;
        background: #fff4ef !important;
      }
      .rw-tooltip-shimmer {
        position: absolute !important;
        inset: 0 !important;
        border-radius: 20px !important;
        overflow: hidden !important;
        pointer-events: none !important;
      }
      .rw-tooltip-shimmer::before {
        content: "" !important;
        position: absolute !important;
        top: 0 !important;
        left: -120% !important;
        width: 65% !important;
        height: 100% !important;
        background: linear-gradient(90deg, transparent, rgba(239, 159, 132, 0.2), transparent) !important;
        transform: skewX(-25deg) !important;
        animation: rw-shimmer-sweep 3.6s infinite ease-in-out !important;
      }
      @keyframes rw-shimmer-sweep {
        0%, 35% {
          left: -120%;
        }
        65%, 100% {
          left: 220%;
        }
      }
      .rw-tooltip-body {
        display: flex !important;
        align-items: center !important;
        gap: 7px !important;
        user-select: none !important;
        position: relative !important;
        z-index: 1 !important;
      }
      .rw-tooltip-emoji {
        font-size: 16px !important;
        line-height: 1 !important;
        display: inline-block !important;
        transform-origin: center center !important;
        animation: rw-heart-pulse 2.2s infinite ease-in-out !important;
      }
      @keyframes rw-heart-pulse {
        0%, 100% {
          transform: scale(1);
        }
        14% {
          transform: scale(1.35) rotate(-6deg);
        }
        28% {
          transform: scale(1.08) rotate(4deg);
        }
        42% {
          transform: scale(1.28) rotate(-2deg);
        }
        58% {
          transform: scale(1) rotate(0deg);
        }
      }
      .rw-tooltip-text {
        font-size: 12px !important;
        font-weight: 600 !important;
        color: #2d2a29 !important;
        letter-spacing: 0.2px !important;
      }
      .rw-launcher-tooltip:hover .rw-tooltip-text {
        color: #2d2a29 !important;
      }
      .rw-tooltip-close {
        width: 18px !important;
        height: 18px !important;
        display: flex !important;
        align-items: center !important;
        justify-content: center !important;
        padding: 0 !important;
        border: none !important;
        border-radius: 50% !important;
        background: #f5f5f5 !important;
        color: #6b6560 !important;
        cursor: pointer !important;
        font-size: 13px !important;
        line-height: 1 !important;
        margin-left: 2px !important;
      }
      .rw-tooltip-close:hover {
        background: #ef9f84 !important;
        color: #2d2a29 !important;
      }
      #rentzy-widget-root.rw-is-open .rw-launcher-tooltip {
        opacity: 0 !important;
        pointer-events: none !important;
      }
      .rw-quick-actions-region {
        position: relative !important;
        flex: 0 0 auto !important;
        z-index: 4 !important;
      }
      .rw-quick-toggle[aria-expanded="true"] svg {
        transform: rotate(180deg) !important;
      }
      .rw-footer-container {
        position: relative !important;
        z-index: 3 !important;
      }
      .rw-quick-actions-panel {
        position: absolute !important;
        z-index: 5 !important;
        right: 8px !important;
        bottom: calc(100% + 8px) !important;
        left: 8px !important;
        max-height: min(220px, 35dvh, max(48px, calc(100dvh - 180px))) !important;
        box-sizing: border-box !important;
        overflow-y: auto !important;
        padding: 12px !important;
        border: 1px solid #eadbd5 !important;
        border-radius: 14px !important;
        background: #ffffff !important;
        box-shadow: 0 10px 24px rgba(65, 39, 31, 0.11) !important;
        opacity: 0 !important;
        visibility: hidden !important;
        pointer-events: none !important;
        transform: translateY(12px) !important;
        transition: opacity 220ms ease, transform 220ms ease, visibility 0s linear 220ms !important;
      }
      .rw-quick-toggle {
        display: flex !important;
        align-items: center !important;
        justify-content: center !important;
        flex: 0 0 36px !important;
        width: 36px !important;
        height: 36px !important;
        border: 1px solid #e5e5e5 !important;
        border-radius: 10px !important;
        background: #ffffff !important;
        color: #934224 !important;
        cursor: pointer !important;
        transition: background-color 150ms ease, border-color 150ms ease !important;
      }
      .rw-quick-toggle:hover {
        border-color: #d77250 !important;
        background: #fff6f0 !important;
      }
      .rw-quick-toggle svg {
        width: 18px !important;
        height: 18px !important;
        transition: transform 200ms ease !important;
      }
      .rw-quick-actions-panel--open {
        opacity: 1 !important;
        visibility: visible !important;
        pointer-events: auto !important;
        transform: translateY(0) !important;
        transition-delay: 0s !important;
      }
      .rw-quick-actions-heading {
        margin-bottom: 8px !important;
        color: #6b6560 !important;
        font: 500 11px/1.4 "Plus Jakarta Sans", Arial, sans-serif !important;
      }
      .rw-quick-actions-list {
        display: flex !important;
        flex-wrap: wrap !important;
        gap: 7px !important;
      }
      .rw-quick-action {
        min-height: 38px !important;
        padding: 8px 11px !important;
        border: 1px solid #ebcdbb !important;
        border-radius: 999px !important;
        background: #fff6f0 !important;
        color: #633b2d !important;
        font: 600 11.5px/1.3 "Plus Jakarta Sans", Arial, sans-serif !important;
        cursor: pointer !important;
      }
      .rw-quick-action:hover {
        border-color: #dfad91 !important;
        background: #f7ddcc !important;
      }
      .rw-quick-action:focus-visible,
      .rw-quick-toggle:focus-visible {
        outline: 2px solid #934224 !important;
        outline-offset: 2px !important;
      }
      .rw-quick-replies {
        display: flex !important;
        flex-direction: column !important;
        gap: 6px !important;
        margin-top: 8px !important;
        padding-top: 8px !important;
        border-top: 1px dashed rgba(232, 228, 220, 0.9) !important;
        width: 100% !important;
      }
      .rw-pill-btn {
        display: flex !important;
        align-items: center !important;
        justify-content: space-between !important;
        width: 100% !important;
        padding: 7px 11px !important;
        border: 1px solid rgba(238, 124, 85, 0.35) !important;
        border-radius: 8px !important;
        background: #fff4ef !important;
        color: #934224 !important;
        font-size: 11.5px !important;
        font-weight: 600 !important;
        line-height: 1.3 !important;
        cursor: pointer !important;
        font-family: inherit !important;
        text-align: left !important;
        box-sizing: border-box !important;
        transition: all 0.16s ease !important;
      }
      .rw-pill-btn:hover {
        background: #f7ddcc !important;
        color: #633b2d !important;
        transform: translateX(2px) !important;
        box-shadow: 0 2px 6px rgba(238, 124, 85, 0.25) !important;
      }
      .rw-pill-btn.rw-pill-is-upcoming {
        border-color: rgba(156, 149, 142, 0.35) !important;
        background: #f7f6f4 !important;
        color: #635d57 !important;
      }
      .rw-pill-btn.rw-pill-is-upcoming:hover {
        background: #ede9e3 !important;
        border-color: #ee7c55 !important;
        color: #1a1817 !important;
      }
      .rw-pill-badge {
        font-size: 8px !important;
        font-weight: 700 !important;
        text-transform: uppercase !important;
        letter-spacing: 0.3px !important;
        padding: 1.5px 4.5px !important;
        border-radius: 3px !important;
        background: rgba(156, 149, 142, 0.18) !important;
        color: #7d766f !important;
        line-height: 1.1 !important;
        flex-shrink: 0 !important;
        margin-left: 6px !important;
      }
      .rw-contact-badge,
      .rw-phone-badge,
      .rw-address-badge {
        display: flex !important;
        flex-direction: column !important;
        gap: 3px !important;
        padding: 7px 11px !important;
        margin: 4px 0 2px 0 !important;
        border-radius: 9px !important;
        background: #fff9f6 !important;
        color: #2d2a29 !important;
        border: 1px solid rgba(238, 124, 85, 0.45) !important;
        font-size: 12px !important;
        line-height: 1.4 !important;
        text-decoration: none !important;
        box-shadow: 0 1.5px 5px rgba(238, 124, 85, 0.1) !important;
        transition: all 0.18s ease !important;
        width: 100% !important;
        box-sizing: border-box !important;
      }
      .rw-contact-badge:hover,
      .rw-phone-badge:hover,
      .rw-address-badge:hover {
        background: #fff4ef !important;
        border-color: #ee7c55 !important;
        color: #2d2a29 !important;
        transform: translateY(-1px) !important;
        box-shadow: 0 3px 9px rgba(238, 124, 85, 0.22) !important;
      }
      .rw-contact-main,
      .rw-addr-main {
        display: flex !important;
        align-items: flex-start !important;
        gap: 6px !important;
      }
      .rw-contact-main .rw-hl-icon,
      .rw-addr-main .rw-hl-icon {
        width: 13px !important;
        height: 13px !important;
        flex-shrink: 0 !important;
        margin-top: 2px !important;
      }
      .rw-phone-badge .rw-hl-icon {
        color: #bd5938 !important;
      }
      .rw-address-badge .rw-hl-icon {
        color: #ee7c55 !important;
      }
      .rw-contact-text,
      .rw-addr-text {
        font-weight: 600 !important;
        color: #2b2620 !important;
      }
      .rw-contact-hint,
      .rw-addr-hint {
        display: inline-flex !important;
        align-items: center !important;
        gap: 3px !important;
        font-size: 10.5px !important;
        font-weight: 600 !important;
        margin-left: 19px !important;
        letter-spacing: 0.2px !important;
        transition: color 0.15s ease !important;
      }
      .rw-phone-badge .rw-contact-hint,
      .rw-phone-badge .rw-addr-hint {
        color: #bd5938 !important;
      }
      .rw-address-badge .rw-contact-hint,
      .rw-address-badge .rw-addr-hint {
        color: #934224 !important;
      }
      .rw-phone-badge:hover .rw-contact-hint,
      .rw-phone-badge:hover .rw-addr-hint {
        color: #934224 !important;
      }
      .rw-address-badge:hover .rw-contact-hint,
      .rw-address-badge:hover .rw-addr-hint {
        color: #bd5938 !important;
      }
      .rw-membership-card {
        margin-top: 10px !important;
        padding-top: 8px !important;
        border-top: 1px dashed rgba(232, 228, 220, 0.9) !important;
        width: 100% !important;
      }
      .rw-membership-btn {
        display: flex !important;
        align-items: center !important;
        justify-content: space-between !important;
        width: 100% !important;
        padding: 9px 13px !important;
        border-radius: 9px !important;
        background: linear-gradient(135deg, #1f1d1a 0%, #2f2a24 100%) !important;
        color: #fff4ef !important;
        border: 1px solid #ee7c55 !important;
        text-decoration: none !important;
        font-size: 12px !important;
        font-weight: 600 !important;
        box-shadow: 0 3px 10px rgba(0, 0, 0, 0.12) !important;
        transition: all 0.2s ease !important;
        box-sizing: border-box !important;
      }
      .rw-membership-btn:hover {
        background: linear-gradient(135deg, #2b2722 0%, #3d362e 100%) !important;
        color: #ffffff !important;
        border-color: #ef9f84 !important;
        transform: translateY(-1.5px) !important;
        box-shadow: 0 5px 14px rgba(238, 124, 85, 0.28) !important;
      }
      .rw-mbtn-left {
        display: flex !important;
        align-items: center !important;
        gap: 7px !important;
        min-width: 0 !important;
      }
      .rw-mbtn-icon {
        font-size: 14px !important;
        line-height: 1 !important;
        flex-shrink: 0 !important;
      }
      .rw-mbtn-text {
        font-size: 12px !important;
        font-weight: 600 !important;
        white-space: nowrap !important;
        overflow: hidden !important;
        text-overflow: ellipsis !important;
      }
      .rw-mbtn-arrow {
        width: 14px !important;
        height: 14px !important;
        flex-shrink: 0 !important;
        color: #ee7c55 !important;
        transition: transform 0.18s ease !important;
      }
      .rw-membership-btn:hover .rw-mbtn-arrow {
        transform: translateX(3px) !important;
        color: #ffffff !important;
      }
      .rw-section-header {
        margin: 11px 0 5px 0 !important;
        padding: 3px 0 3px 9px !important;
        border-left: 3px solid #ee7c55 !important;
        line-height: 1.48 !important;
      }
      .rw-package-header {
        background: linear-gradient(90deg, rgba(238, 124, 85, 0.12) 0%, transparent 100%) !important;
        border-radius: 0 6px 6px 0 !important;
        padding: 4px 0 4px 10px !important;
        margin: 12px 0 6px 0 !important;
      }
      .rw-package-header .rw-sec-title {
        color: #934224 !important;
        font-weight: 800 !important;
        letter-spacing: 0.25px !important;
      }
      .rw-group-header {
        border-left: 3px solid #934224 !important;
        margin-top: 14px !important;
      }
      .rw-sec-title {
        font-weight: 700 !important;
        color: #1a1817 !important;
        font-size: 13px !important;
      }
      .rw-sec-badge {
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        width: 17px !important;
        height: 17px !important;
        background: #bd5938 !important;
        color: #ffffff !important;
        border-radius: 50% !important;
        font-size: 10px !important;
        font-weight: 700 !important;
        margin-right: 6px !important;
        vertical-align: middle !important;
      }
      .rw-sec-desc {
        display: block !important;
        font-weight: 400 !important;
        color: #4a453e !important;
        font-size: 12.5px !important;
        margin-top: 3px !important;
      }
      .rw-sub-bullet-item {
        display: flex !important;
        align-items: flex-start !important;
        gap: 7px !important;
        margin: 3px 0 3px 14px !important;
        line-height: 1.5 !important;
      }
      .rw-sub-bullet-dot {
        color: #bd5938 !important;
        font-size: 13px !important;
        font-weight: 700 !important;
        flex-shrink: 0 !important;
        line-height: 1.35 !important;
      }
      .rw-sub-bullet-text {
        flex: 1 !important;
        min-width: 0 !important;
        color: #3a3530 !important;
        font-size: 12.5px !important;
      }
      .rw-sub-opt-title {
        color: #1a1817 !important;
        font-weight: 700 !important;
      }
      .rw-note-box {
        margin: 7px 0 !important;
        padding: 6px 11px !important;
        background: #fff9f6 !important;
        border: 1px dashed rgba(238, 124, 85, 0.45) !important;
        border-left: 3px solid #ee7c55 !important;
        border-radius: 6px !important;
        font-size: 12px !important;
        line-height: 1.52 !important;
        color: #3a3530 !important;
      }
      .rw-note-label {
        font-weight: 700 !important;
        color: #934224 !important;
        margin-right: 4px !important;
      }
      .rw-note-content {
        color: #3a3530 !important;
      }
      .rw-contact-card { margin: 10px; padding: 12px; border: 1px solid #e8cfc3; border-radius: 12px; background: #fffaf7; color: #2d2a29; }
      .rw-contact-heading { display: flex; gap: 8px; }
      .rw-contact-heading p { margin: 5px 0 10px; font-size: 12px; }
      .rw-contact-dismiss { margin-left: auto; background: transparent; border: 0; font-size: 20px; }
      .rw-contact-label { display: block; margin: 6px 0 3px; font-size: 12px; }
      .rw-contact-card input { box-sizing: border-box; width: 100%; min-height: 36px; padding: 7px; border: 1px solid #e8cfc3; border-radius: 8px; }
      .rw-contact-optional { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
      .rw-contact-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 10px; }
      .rw-contact-actions button { padding: 7px 10px; border: 1px solid #bd7157; border-radius: 8px; background: white; }
      .rw-contact-actions button[type="submit"] { background: #bd7157; color: white; }
      .rw-contact-error { color: #9d3029; font-size: 12px; }
      .rw-session-banner {
        flex-direction: column !important;
        align-items: flex-start !important;
        gap: 8px !important;
        width: calc(100% - 24px) !important;
        max-width: none !important;
        margin: 8px 12px !important;
        padding: 10px 12px !important;
        box-sizing: border-box !important;
        border-radius: 12px !important;
      }
      .rw-session-banner p {
        margin: 0 !important;
      }
      .rw-session-action-btn {
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        min-height: 34px !important;
        padding: 7px 14px !important;
        border: 1px solid #dfad91 !important;
        border-radius: 999px !important;
        background: #fff6f0 !important;
        color: #633b2d !important;
        font: 600 12px/1.3 "Plus Jakarta Sans", Arial, sans-serif !important;
        cursor: pointer !important;
        transition: background 160ms ease, border-color 160ms ease, transform 160ms ease !important;
      }
      .rw-session-action-btn:hover:not(:disabled) {
        border-color: #bd5938 !important;
        background: #f7ddcc !important;
      }
      .rw-session-action-btn--primary {
        border-color: transparent !important;
        background: linear-gradient(135deg, #bd5938 0%, #934224 100%) !important;
        color: #ffffff !important;
        box-shadow: 0 2px 8px rgba(147, 66, 36, 0.22) !important;
      }
      .rw-session-action-btn--primary:hover:not(:disabled) {
        border-color: transparent !important;
        background: linear-gradient(135deg, #934224 0%, #7d361c 100%) !important;
        transform: translateY(-1px) !important;
      }
      .rw-session-action-btn:focus-visible {
        outline: 2px solid #934224 !important;
        outline-offset: 2px !important;
      }
      .rw-session-action-btn:disabled {
        opacity: 0.55 !important;
        cursor: not-allowed !important;
        transform: none !important;
      }
      @keyframes rw-spin {
        to {
          transform: rotate(360deg);
        }
      }
      .rw-header-actions button.rw-is-loading {
        background: #fff4ef !important;
        color: #934224 !important;
        cursor: wait !important;
      }
      .rw-header-actions button.rw-is-loading svg {
        animation: rw-spin 0.8s linear infinite !important;
      }
      .rw-session-action-btn.rw-is-loading {
        gap: 8px !important;
        opacity: 0.88 !important;
        cursor: wait !important;
      }
      .rw-input-box:disabled,
      .rw-attach-btn:disabled,
      .rw-quick-toggle:disabled,
      .rw-quick-action:disabled,
      .rw-send-btn:disabled,
      .rw-attachment-remove-btn:disabled,
      .rw-contact-card input:disabled,
      .rw-contact-dismiss:disabled,
      .rw-contact-actions button:disabled {
        opacity: 0.55 !important;
        cursor: not-allowed !important;
        transform: none !important;
      }
      .rw-chat-window.rw-session-expired .rw-pill-btn,
      .rw-chat-window.rw-session-expired .rw-welcome-upload {
        opacity: 0.55 !important;
        cursor: not-allowed !important;
        pointer-events: none !important;
        transform: none !important;
        box-shadow: none !important;
      }
      .rw-btn-spinner {
        width: 13px !important;
        height: 13px !important;
        flex: none !important;
        box-sizing: border-box !important;
        border: 2px solid currentColor !important;
        border-right-color: transparent !important;
        border-radius: 50% !important;
        animation: rw-spin 0.75s linear infinite !important;
      }
      .rw-product-availability-row {
        display: flex !important;
        margin: 0 0 6px !important;
      }
      .rw-product-availability {
        display: inline-flex !important;
        align-items: center !important;
        padding: 2px 7px !important;
        border-radius: 999px !important;
        font-size: 9.5px !important;
        font-weight: 700 !important;
        line-height: 1.3 !important;
      }
      .rw-availability-available {
        color: #237a4b !important;
        background: #edf9f2 !important;
        border: 1px solid #bfe6cf !important;
      }
      .rw-availability-coming_soon {
        color: #ffffff !important;
        background: #8996bd !important;
        border: 1px solid #7885ad !important;
      }
      .rw-msg-grouped {
        margin-top: -6px !important;
      }
      .rw-bot-icon-spacer {
        width: 26px !important;
        height: 1px !important;
        flex: 0 0 26px !important;
      }
      .rw-md-table-wrap {
        margin: 8px 0 !important;
        max-width: 100% !important;
        overflow-x: auto !important;
        -webkit-overflow-scrolling: touch !important;
        border: 1px solid #eadad2 !important;
        border-radius: 10px !important;
        background: #fffdfb !important;
      }
      .rw-md-table {
        width: 100% !important;
        border-collapse: collapse !important;
        font-size: 11.5px !important;
        line-height: 1.45 !important;
        word-break: normal !important;
        overflow-wrap: normal !important;
      }
      .rw-md-table th,
      .rw-md-table td {
        padding: 6px 8px !important;
        border-bottom: 1px solid #efe4dc !important;
        border-right: 1px solid #efe4dc !important;
        text-align: left !important;
        vertical-align: top !important;
        word-break: normal !important;
        overflow-wrap: break-word !important;
      }
      .rw-md-table thead th {
        background: #fdf3ee !important;
        color: #6b2b39 !important;
        font-weight: 700 !important;
        white-space: nowrap !important;
      }
      .rw-md-table td {
        min-width: 88px !important;
      }
      .rw-md-table td:first-child {
        font-weight: 600 !important;
        color: #2d1b22 !important;
      }
      .rw-md-table th:last-child,
      .rw-md-table td:last-child {
        border-right: 0 !important;
      }
      .rw-md-table tr:last-child td {
        border-bottom: 0 !important;
      }
      .rw-md-table .rw-td-center { text-align: center !important; }
      .rw-md-table .rw-td-right { text-align: right !important; }
      .rw-knowledge-assets {
        margin-top: 10px !important;
        display: grid !important;
        gap: 8px !important;
      }
      .rw-knowledge-assets-label {
        font-size: 11px !important;
        font-weight: 700 !important;
        color: #6b7280 !important;
      }
      .rw-knowledge-assets-grid {
        display: grid !important;
        grid-template-columns: repeat(auto-fit, minmax(128px, 1fr)) !important;
        gap: 8px !important;
      }
      .rw-knowledge-asset-card {
        display: flex !important;
        flex-direction: column !important;
        padding: 0 !important;
        border: 1px solid #e5e7eb !important;
        border-radius: 10px !important;
        overflow: hidden !important;
        background: #ffffff !important;
        cursor: zoom-in !important;
        text-align: left !important;
      }
      .rw-knowledge-asset-thumb {
        width: 100% !important;
        height: 110px !important;
        object-fit: cover !important;
        display: block !important;
        background: #f3f4f6 !important;
      }
      .rw-knowledge-asset-caption {
        padding: 6px 8px !important;
        font-size: 11px !important;
        font-weight: 600 !important;
        color: #374151 !important;
        display: flex !important;
        justify-content: space-between !important;
        align-items: center !important;
        gap: 6px !important;
      }
      .rw-knowledge-asset-title {
        overflow: hidden !important;
        text-overflow: ellipsis !important;
        white-space: nowrap !important;
      }
      .rw-knowledge-asset-zoom {
        flex-shrink: 0 !important;
        color: #d94f62 !important;
        font-size: 10.5px !important;
      }
      .rw-lightbox-backdrop {
        position: fixed !important;
        inset: 0 !important;
        z-index: 2147483647 !important;
        background: rgba(17, 24, 39, 0.78) !important;
        display: flex !important;
        align-items: center !important;
        justify-content: center !important;
        padding: 18px !important;
      }
      .rw-lightbox-dialog {
        position: relative !important;
        max-width: min(92vw, 760px) !important;
        max-height: 90vh !important;
        background: #ffffff !important;
        border-radius: 14px !important;
        padding: 12px !important;
        display: flex !important;
        flex-direction: column !important;
        gap: 8px !important;
        box-shadow: 0 20px 50px rgba(0, 0, 0, 0.35) !important;
      }
      .rw-lightbox-head {
        display: flex !important;
        align-items: center !important;
        justify-content: space-between !important;
        gap: 12px !important;
      }
      .rw-lightbox-title {
        font-size: 13px !important;
        font-weight: 700 !important;
        color: #111827 !important;
      }
      .rw-lightbox-close {
        border: 0 !important;
        background: #f3f4f6 !important;
        color: #111827 !important;
        width: 28px !important;
        height: 28px !important;
        border-radius: 999px !important;
        font-size: 18px !important;
        line-height: 1 !important;
        cursor: pointer !important;
      }
      .rw-lightbox-img {
        max-width: 100% !important;
        max-height: calc(90vh - 76px) !important;
        object-fit: contain !important;
        border-radius: 8px !important;
      }
      @media (max-width: 360px) { .rw-contact-optional { grid-template-columns: 1fr; } }
    `;
    document.head.appendChild(styleEl);
  }

  /* ============================================================
     SESSION & USER PROFILE (LOCALSTORAGE + REDIS TTL 24H)
     ============================================================ */

  const STORAGE_KEY_SESSION = "rentzy_askme_session_id";
  const STORAGE_KEY_SESSION_TOKEN = "rentzy_askme_session_token";
  const STORAGE_KEY_PROFILE = "rentzy_user_profile";
  const DEFAULT_INPUT_PLACEHOLDER = "Nhập câu hỏi hoặc tải ảnh";
  // Customer identity is backend-owned. Remove legacy raw profile data that
  // older widget versions stored in the browser.
  localStorage.removeItem(STORAGE_KEY_PROFILE);

  let SESSION_ID = localStorage.getItem(STORAGE_KEY_SESSION);
  let SESSION_TOKEN = localStorage.getItem(STORAGE_KEY_SESSION_TOKEN);
  if (!SESSION_ID || !SESSION_TOKEN) {
    SESSION_ID = null;
    SESSION_TOKEN = null;
    localStorage.removeItem(STORAGE_KEY_SESSION);
    localStorage.removeItem(STORAGE_KEY_SESSION_TOKEN);
  }

  function storeSessionCredentials(data) {
    SESSION_ID = data.session_id;
    SESSION_TOKEN = data.session_token;
    localStorage.setItem(STORAGE_KEY_SESSION, SESSION_ID);
    localStorage.setItem(STORAGE_KEY_SESSION_TOKEN, SESSION_TOKEN);
  }

  async function createSecureSession() {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), CHAT_HISTORY_REQUEST_TIMEOUT_MS);
    try {
      const response = await fetch(`${apiBaseUrl}/api/v1/chat/session`, { method: "POST", signal: controller.signal });
      const data = await readApiResponse(response);
      if (!data.session_id || !data.session_token) throw new Error("Invalid session response");
      storeSessionCredentials(data);
      return true;
    } finally {
      clearTimeout(timeout);
    }
  }

  let historyLoaded = false;
  let historyLoadPromise = null;
  let sessionExpired = false;

  async function readApiResponse(response) {
    if (response.ok) return response.json();
    const payload = await response.json().catch(() => null);
    const error = new Error(`HTTP ${response.status}`);
    error.httpStatus = response.status;
    error.code = payload?.code;
    throw error;
  }

  function sessionFailureMessage(error, fallback) {
    if (error?.code === "session_invalid" || error?.httpStatus === 401) {
      sessionExpired = true;
      flushActiveBotDelivery();
      clearPendingBurst();
      closeQuickActions();
      const root = widgetRoot();
      if (root) {
        root.sessionExpired = true;
        root.sessionNotice = "Phiên đã hết hạn. Nội dung vẫn được giữ ở đây. Bạn có thể bắt đầu cuộc trò chuyện mới.";
      }
      return "Phiên đã hết hạn. Bạn chọn bắt đầu cuộc trò chuyện mới để tiếp tục nhé.";
    }
    if (error?.code === "session_store_unavailable") return "Dịch vụ phiên chat đang gián đoạn. Nội dung vẫn được giữ; bạn thử lại sau nhé.";
    return fallback;
  }

  function clearSubmittedDraft(text, file = null) {
    const input = document.getElementById("rw-input");
    if (input && input.value.trim() === (text || "").trim()) {
      input.value = "";
      input.style.height = "36px";
    }
    if (file && selectedImageFile === file) clearSelectedImage();
  }

  function removeRejectedMessages(indices, error) {
    if (error?.httpStatus !== 401) return;
    const root = widgetRoot();
    const list = Array.isArray(indices) ? indices : [indices];
    const dropSet = new Set(list.filter((idx) => Number.isInteger(idx)));
    if (root && dropSet.size > 0) {
      root.messageItems = root.messageItems.filter((_, i) => !dropSet.has(i));
    }
  }

  function removeRejectedMessage(index, error) {
    removeRejectedMessages([index], error);
  }

  /* ============================================================
     STATE
     ============================================================ */

  let isOpen = false;
  let isSending = false;
  let tooltipTimer = null;
  let selectedImageFile = null;
  let selectedImageDataUrl = null;
  let burstBuffer = [];
  let burstWaiters = [];
  let burstTimerId = null;
  let burstDeadlineMs = 0;
  let lastInputActivityMs = 0;
  let requestQueue = [];
  let queueRunning = false;
  let activeBotDelivery = null;

  /* ============================================================
     HELPERS
     ============================================================ */

  function esc(value) {
    if (value == null) return "";
    if (typeof value === "object") {
      value = value.title || value.name || JSON.stringify(value);
    }
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  function safeHttpUrl(value, fallback = "") {
    try {
      const url = new URL(String(value || ""));
      return url.protocol === "https:" || url.protocol === "http:" ? url.href : fallback;
    } catch (_) {
      return fallback;
    }
  }

  function resolveKnowledgeAssetUrl(rawUrl) {
    const clean = String(rawUrl || "").trim();
    if (!clean) return "";
    if (/^\/api\/v1\/knowledge\/assets\/[A-Za-z0-9_-]+$/.test(clean)) {
      const base = String(apiBaseUrl || "").replace(/\/+$/, "");
      return `${base}${clean}`;
    }
    return safeHttpUrl(clean, "");
  }

  function collectKnowledgeAssets(sources) {
    if (!Array.isArray(sources)) return [];
    const seen = new Set();
    const collected = [];
    for (const src of sources) {
      if (!src || !Array.isArray(src.asset_urls)) continue;
      const docTitle = String(src.document_title || "Tài liệu Rentzy").trim() || "Tài liệu Rentzy";
      for (const rawUrl of src.asset_urls) {
        const resolved = resolveKnowledgeAssetUrl(rawUrl);
        if (!resolved || seen.has(resolved)) continue;
        seen.add(resolved);
        collected.push({ url: resolved, title: docTitle });
        if (collected.length >= 2) return collected;
      }
    }
    return collected;
  }

  function openKnowledgeLightbox(url, title) {
    closeKnowledgeLightbox();
    const backdrop = document.createElement("div");
    backdrop.id = "rw-knowledge-lightbox";
    backdrop.className = "rw-lightbox-backdrop";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.innerHTML = `
      <div class="rw-lightbox-dialog">
        <div class="rw-lightbox-head">
          <span class="rw-lightbox-title">${esc(title || "Ảnh tài liệu Rentzy")}</span>
          <button type="button" class="rw-lightbox-close" aria-label="Đóng ảnh">×</button>
        </div>
        <img src="${esc(url)}" alt="${esc(title || "Ảnh tài liệu Rentzy")}" class="rw-lightbox-img" />
      </div>
    `;
    const closeBtn = backdrop.querySelector(".rw-lightbox-close");
    if (closeBtn) closeBtn.addEventListener("click", closeKnowledgeLightbox);
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) closeKnowledgeLightbox();
    });
    document.body.appendChild(backdrop);
  }

  function closeKnowledgeLightbox() {
    const existing = document.getElementById("rw-knowledge-lightbox");
    if (existing) existing.remove();
  }

  function now() {
    return new Date().toLocaleTimeString("vi-VN", {
      hour: "2-digit",
      minute: "2-digit"
    });
  }

  /* ============================================================
     MINIMAL MARKDOWN PARSER & ENTITY HIGHLIGHTER
     ============================================================ */

  function isMarkdownTableSeparator(line) {
    const trimmed = String(line || "").trim();
    if (!trimmed.includes("-") || !trimmed.includes("|")) return false;
    return /^\|?(?:\s*:?-{2,}:?\s*\|)+\s*(?::?-{2,}:?\s*\|?)?$/.test(trimmed);
  }

  function splitMarkdownTableRow(line) {
    const trimmed = String(line || "").trim().replace(/^\|/, "").replace(/\|$/, "");
    return trimmed
      .replace(/\\\|/g, "\x00PIPE\x00")
      .split("|")
      .map((cell) => cell.replace(/\x00PIPE\x00/g, "|").trim());
  }

  function parseMarkdownTableAlignments(separatorLine) {
    return splitMarkdownTableRow(separatorLine).map((cell) => {
      const clean = cell.trim();
      if (clean.startsWith(":") && clean.endsWith(":")) return "center";
      if (clean.endsWith(":")) return "right";
      return "left";
    });
  }

  function renderMarkdownTable(headers, alignments, bodyRows) {
    const alignClass = (idx) => {
      const align = alignments[idx];
      if (align === "center") return ' class="rw-td-center"';
      if (align === "right") return ' class="rw-td-right"';
      return "";
    };
    const headHtml = `<tr>${headers.map((h, idx) => `<th${alignClass(idx)}>${h}</th>`).join("")}</tr>`;
    const bodyHtml = bodyRows.map((cells) => {
      const normalized = headers.map((_, idx) => cells[idx] ?? "");
      return `<tr>${normalized.map((c, idx) => `<td${alignClass(idx)}>${c}</td>`).join("")}</tr>`;
    }).join("");
    return `<div class="rw-md-table-wrap"><table class="md-table rw-md-table"><thead>${headHtml}</thead><tbody>${bodyHtml}</tbody></table></div>`;
  }

  function renderMarkdownLine(line) {
    const trimmed = line.trim();
    if (!trimmed) return "";

    // 1. Markdown Heading: ### Title or ## Title
    const hMatch = trimmed.match(/^#{1,3}\s+(.+)/);
    if (hMatch) {
      return `<div class="rw-section-header"><span class="rw-sec-title">${hMatch[1]}</span></div>`;
    }

    // 2. Note / Callout Box (Lưu ý / Ghi chú) - Tối giản, thanh lịch, KHÔNG icon đèn
    const noteMatch = line.match(/^\s*(?:[-•*]\s*)?(?:<em>|<strong>)?(Lưu ý|Ghi chú)(?:<\/strong>|<\/em>)?:?\s*(.+)/i);
    if (noteMatch) {
      return `<div class="rw-note-box"><span class="rw-note-label">${noteMatch[1]}:</span><span class="rw-note-content">${noteMatch[2]}</span></div>`;
    }

    // 3. Section Headers (Ý chính / Tiêu đề mục lớn / Tên các gói hội viên)
    // Dạng A: "1. <strong>Về hình thức đặt cọc:</strong> ..." hoặc "1. **Gói 2.990.000đ**"
    const numSecMatch = line.match(/^\s*(\d+)\.\s+(?:<strong>)?((?:Về|Chính sách|Bảng giá|Quy trình|Thời gian|Quyền lợi|Hình thức|Gói|GÓI)[^:<]+)(?:<\/strong>)?:?\s*(.*)$/i);
    if (numSecMatch) {
      const badge = numSecMatch[1];
      const title = numSecMatch[2];
      const rest = numSecMatch[3] ? `<span class="rw-sec-desc">${numSecMatch[3]}</span>` : "";
      const isPkg = /^gói/i.test(title);
      return `<div class="rw-section-header ${isPkg ? 'rw-package-header' : ''}"><span class="rw-sec-badge">${badge}</span><span class="rw-sec-title">${title}</span>${rest}</div>`;
    }

    // Dạng B: "• Về hình thức đặt cọc: ..." hoặc "**Nhóm Gói Bạn Thân**"
    const topicSecMatch = line.match(/^\s*(?:[-•*]\s+)?(?:<strong>)?((?:Về\s+(?:hình thức|chính sách|giá|bảng giá|quy trình|thời gian|gói)|Nhóm\s+Gói|Nhóm\s+gói)[^:<]+)(?:<\/strong>)?:?\s*(.*)$/i);
    if (topicSecMatch) {
      const title = topicSecMatch[1];
      const rest = topicSecMatch[2] ? `<span class="rw-sec-desc">${topicSecMatch[2]}</span>` : "";
      return `<div class="rw-section-header rw-group-header"><span class="rw-sec-title">${title}</span>${rest}</div>`;
    }

    // 4. Sub-items / Sub-options (Tiểu mục / Ý con thụt lề hoặc các phương án)
    // Dạng A: Dòng bắt đầu bằng Cách 1/2, Bước 1/2, Phương án 1/2
    const optMatch = line.match(/^\s*(?:[-•*]\s+)?((?:Cách|Bước|Phương án|Tùy chọn)\s*\d+[^:]*:\s*)(.+)/i);
    if (optMatch) {
      return `<div class="rw-sub-bullet-item"><span class="rw-sub-bullet-dot">›</span><span class="rw-sub-bullet-text"><strong class="rw-sub-opt-title">${optMatch[1]}</strong>${optMatch[2]}</span></div>`;
    }

    // Dạng B: Dòng có thụt lề 2+ khoảng trắng trước dấu gạch đầu dòng (indented sub-bullet)
    const indentedBulletMatch = line.match(/^\s{2,}[-•*]\s+(.+)/);
    if (indentedBulletMatch) {
      return `<div class="rw-sub-bullet-item"><span class="rw-sub-bullet-dot">›</span><span class="rw-sub-bullet-text">${indentedBulletMatch[1]}</span></div>`;
    }

    // 5. Standard Numbered List item
    const numMatch = line.match(/^\s*(\d+)\.\s+(.+)/);
    if (numMatch) {
      return `<div class="rw-num-item"><span class="rw-num-idx">${numMatch[1]}.</span><span class="rw-num-text">${numMatch[2]}</span></div>`;
    }

    // 6. Standard Bullet List item
    const bulletMatch = line.match(/^\s*[-•*]\s+(.+)/);
    if (bulletMatch) {
      return `<div class="rw-bullet-item"><span class="rw-bullet-dot">•</span><span class="rw-bullet-text">${bulletMatch[1]}</span></div>`;
    }

    return line;
  }

  function renderMarkdown(raw, linkedMapUrls = new Set()) {
    if (!raw) return "";

    let text = esc(String(raw).replace(/\r\n?/g, "\n"));

    // 1. Detect and strip membership link so we can render it as a luxury CTA button
    let hasMembershipLink = false;
    if (/https:\/\/rentzy\.vn\/member-ship\/?/i.test(text)) {
      hasMembershipLink = true;
      // Strip any preceding sentence referencing the link or the link itself
      text = text.replace(
        /(?:(?:[-•*]\s*)?(?:Nàng|Bạn|Khách hàng)?\s*[^.\n]*?(?:tham khảo|đăng ký|quyền lợi|xem thêm|tại đây|tìm hiểu)[^:\n]*?:\s*)?(?:\[[^\]]*\]\()?https:\/\/rentzy\.vn\/member-ship\/?\)?/gi,
        ""
      );
    }

    // Strip any dangling introductory phrase like "Tìm hiểu chi tiết các gói hội viên tại:"
    text = text.replace(
      /^\s*(?:[-•*]\s*)?(?:Nàng|Bạn|Khách hàng)?\s*[^.\n]*?(?:tham khảo|đăng ký|quyền lợi|xem thêm|tại đây|tìm hiểu)\s+(?:chi tiết|thêm)?[^:\n]*?:\s*$/gmi,
      ""
    );

    // Strip redundant Zalo text lines since the widget already renders the dedicated Chat Zalo button below
    text = text.replace(
      /(?:(?:[-•*]\s*)?(?:Zalo(?: hỗ trợ| tư vấn)?|Chat Zalo|Liên hệ Zalo)?\s*:\s*)?(?:\[[^\]]*\]\()?https:\/\/zalo\.me\/[^\s\)\<\>]*/gi,
      ""
    );

    // Strip redundant standalone maps URL lines (before creating the address badge so we don't erase its href)
    text = text.replace(
      /(?:(?:[-•*]\s*)?(?:Chỉ đường(?: Google Maps)?|Google Maps|Link chỉ đường)?\s*:\s*)?(?:\[[^\]]*\]\()?https:\/\/maps\.app\.goo\.gl\/[^\s\)\<\>]+/gi,
      ""
    );

    // Clean any raw collections URLs if leaked from LLM
    text = text.replace(
      /(?:tại\s+)?(?:\bhttps:\/\/rentzy\.vn\/collections\/[^\s\)\<\>]*)/gi,
      "tại website Rentzy"
    );

    // Public support phone actions are rendered from structured backend data,
    // never inferred from arbitrary numbers in LLM text.
    // 2. Highlight Showroom Address -> Click to open Google Maps
    const RENTZY_SHOWROOM_MAP_URL = "https://maps.app.goo.gl/ShHNabftWGUSmy6N6";
    text = text.replace(
      /(51\s+(?:đường\s+số|đ\.\s*số|đường)?\s*41[^,\n<]*,\s*(?:phường|p\.)\s*Khánh\s*Hội[^,\n<]*,\s*(?:TP\.\s*Hồ\s*Chí\s*Minh|TPHCM|TP\s+Hồ\s+Chí\s+Minh|Quận\s*4)[^.\n<]*)/gi,
      (match) => {
        linkedMapUrls.add(RENTZY_SHOWROOM_MAP_URL);
        return `<a href="${RENTZY_SHOWROOM_MAP_URL}" target="_blank" rel="noopener noreferrer" class="rw-contact-badge rw-address-badge" title="Nhấn để mở chỉ đường trên Google Maps"><span class="rw-contact-main rw-addr-main"><svg class="rw-hl-icon rw-addr-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2C8.13 2 5 5.13 5 9c0 5.25 7 13 7 13s7-7.75 7-13c0-3.87-3.13-7-7-7zm0 9.5a2.5 2.5 0 110-5 2.5 2.5 0 010 5z"/></svg><span class="rw-contact-text rw-addr-text">${match}</span></span><span class="rw-contact-hint rw-addr-hint">Chỉ đường Google Maps ↗</span></a>`;
      }
    );

    // 4. Markdown link [Text](URL)
    text = text.replace(
      /\[([^\]]+)\]\((https?:\/\/[^\s\)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer" class="rw-link">$1</a>'
    );

    // 5. Standalone URL
    text = text.replace(
      /(^|[\s\(\[\{])(https?:\/\/[^\s<>\)\]\}]+)/g,
      '$1<a href="$2" target="_blank" rel="noopener noreferrer" class="rw-link">$2</a>'
    );

    text = text.replace(/\*\*(.*?)\*\*/g, "<strong>$1</strong>");
    text = text.replace(/(?<!\*)\*(?!\*)([^*]+)\*(?!\*)/g, "<em>$1</em>");

    const lines = text.split(/\n/);
    const htmlLines = [];
    let i = 0;
    while (i < lines.length) {
      const rawLine = lines[i];
      const trimmed = rawLine.trim();
      if (trimmed.includes("|") && i + 1 < lines.length && isMarkdownTableSeparator(lines[i + 1])) {
        const headers = splitMarkdownTableRow(rawLine);
        const alignments = parseMarkdownTableAlignments(lines[i + 1]);
        i += 2;
        const bodyRows = [];
        while (i < lines.length) {
          const rowTrim = lines[i].trim();
          if (!rowTrim || !rowTrim.includes("|") || isMarkdownTableSeparator(rowTrim)) break;
          bodyRows.push(splitMarkdownTableRow(lines[i]));
          i++;
        }
        htmlLines.push(renderMarkdownTable(headers, alignments, bodyRows));
        continue;
      }
      htmlLines.push(renderMarkdownLine(rawLine));
      i++;
    }

    let joined = htmlLines.join("\n");
    joined = joined.replace(/\n\s*\n/g, '<div class="rw-para-gap"></div>');
    joined = joined.replace(/\n/g, "<br>");
    joined = joined.replace(/^(<br>|<div class="rw-para-gap"><\/div>)+/, "");
    joined = joined.replace(/(<br>|<div class="rw-para-gap"><\/div>)+$/, "");

    // 6. Append luxury Membership CTA Button if message relates to membership
    if (hasMembershipLink) {
      joined += `
        <div class="rw-membership-card">
          <a href="https://rentzy.vn/member-ship/" target="_blank" rel="noopener noreferrer" class="rw-membership-btn" title="Nhấn để xem chi tiết và đăng ký gói thành viên Rentzy">
            <span class="rw-mbtn-left">
              <span class="rw-mbtn-icon">👑</span>
              <span class="rw-mbtn-text">Xem chi tiết &amp; Đăng ký Gói thành viên</span>
            </span>
            <svg class="rw-mbtn-arrow" viewBox="0 0 24 24" aria-hidden="true">
              <path d="M5 12h14M12 5l7 7-7 7" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
            </svg>
          </a>
        </div>
      `;
    }

    return joined;
  }

  function buildMascotIconHTML(isStatic = false) {
    return `
      <svg class="rw-mascot-icon${isStatic ? " rw-mascot-icon--static" : ""}" viewBox="${isStatic ? "4 3 40 40" : "0 0 48 48"}" aria-hidden="true" focusable="false">
        <g class="rw-mascot-hanger">
          <path d="M23.8 14 6.6 28.7c-1.7 1.5-.7 4.3 1.6 4.3h31.2c2.3 0 3.3-2.8 1.6-4.3L23.8 14Z" fill="#fff8f0" stroke="#934224" stroke-width="1.5" stroke-linejoin="round"/>
          <path d="M11 30.2h25.6" stroke="#e9b0a6" stroke-width="1.2" stroke-linecap="round" opacity=".65"/>
          <g class="rw-mascot-eyes" fill="#552b38">
            <ellipse cx="19.7" cy="25.4" rx="1.1" ry="1.4"/>
            <ellipse cx="27.7" cy="25.4" rx="1.1" ry="1.4"/>
          </g>
          <path d="M21.2 28c1.4 1.6 3.7 1.6 5.1 0" fill="none" stroke="#934224" stroke-width="1.3" stroke-linecap="round"/>
          <circle cx="15.9" cy="27.8" r="1.4" fill="#fcbaa4" opacity=".75"/>
          <circle cx="31.5" cy="27.8" r="1.4" fill="#fcbaa4" opacity=".75"/>
          <path d="M18 34.5c-.8 3.4-1.8 5.6-3.8 7M29.5 34.5c.8 3.4 1.8 5.6 3.8 7" fill="none" stroke="#fff8f0" stroke-width="2.3" stroke-linecap="round"/>
          <path d="M37.5 16.8 34 13.5c-2-1.9.5-4.5 2.5-2.7l1 1 1-1c2-1.8 4.5.8 2.5 2.7l-3.5 3.3Z" fill="#fff4ef" stroke="#934224" stroke-width=".9"/>
        </g>
        <g class="rw-mascot-dress">
          <path d="M17.5 17.5 21 19l3 1 3-1 3.5-1.5 4 4.5-4 3-1 4.5 5.7 10.4c-7.2 3.2-15.2 3.2-22.4 0L18.5 29.5l-1-4.5-4-3 4-4.5Z" fill="#fff8f0" stroke="#934224" stroke-width="1.5" stroke-linejoin="round"/>
          <path d="M19 28.5c3.4 1.7 6.6 1.7 10 0" fill="none" stroke="#ee7c55" stroke-width="1.5" stroke-linecap="round"/>
          <path d="M21 19c1.2 2 2.1 3 3 3s1.8-1 3-3" fill="none" stroke="#e9b0a6" stroke-width="1.2" stroke-linecap="round"/>
          <path d="M19 34.5c2.2 1.2 4.4 1.6 6.6 1.7" fill="none" stroke="#e9b0a6" stroke-width="1" stroke-linecap="round"/>
        </g>
        <path d="M23.8 14V11c-2.1-.5-3.1-2-2.7-3.8.4-1.7 2-2.7 3.8-2.4 1.8.3 2.8 1.7 2.5 3.2" fill="none" stroke="#934224" stroke-width="2.8" stroke-linecap="round"/>
      </svg>
    `;
  }

  /* ============================================================
     INITIAL WELCOME BUBBLE HTML (IMAGE-FIRST HERO)
     ============================================================ */

  const QUICK_ACTIONS = [
    { label: "Gói thành viên", query: "Các gói Membership thành viên tại Rentzy gồm những gì?" },
    { label: "Địa chỉ showroom", action: "get_showroom_address", displayText: "Tôi muốn xem địa chỉ showroom Rentzy" },
    { label: "Liên hệ tư vấn", query: "Tôi cần liên hệ tư vấn" }
  ];

  function buildWelcomeHTML() {
    return `
      <div class="rw-welcome-area" id="rw-welcome-card" aria-label="Lời chào Rentzy">
        <div class="rw-msg rw-msg-bot">
          <div class="rw-bot-icon" aria-hidden="true">${buildMascotIconHTML(true)}</div>
          <div class="rw-msg-content">
            <div class="rw-msg-bubble">
              <div class="rw-welcome-text">
                Có mẫu đồ bạn thích rồi? Gửi ảnh để Rentzy tìm mẫu phù hợp cho bạn nhé. Bạn cũng có thể hỏi Rentzy ngay ở đây.
              </div>
              <button type="button" class="rw-welcome-upload" id="rw-welcome-upload-hero">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <rect x="3" y="4" width="18" height="16" rx="2"></rect>
                  <circle cx="8.5" cy="9" r="1.5"></circle>
                  <path d="m4 17 5-5 3.5 3 2.5-2 5 4"></path>
                </svg>
                Gửi ảnh mẫu
              </button>
            </div>
            <span class="rw-msg-time">${now()}</span>
          </div>
        </div>
      </div>
    `;
  }

  /* ============================================================
     CREATE DOM
     ============================================================ */

  // The Lit component below owns the widget DOM and reactive view state.

  class RentzyChatWidget extends LitElement {
    static properties = {
      chatOpen: { state: true },
      quickActionsOpen: { state: true },
      messageItems: { state: true },
      attachmentPreview: { state: true },
      progressKind: { state: true },
      progressStatus: { state: true },
      sending: { state: true },
      resetting: { state: true },
      historyPending: { state: true },
      serverStatus: { state: true },
      contactFormVisible: { state: true },
      contactSubmitting: { state: true },
      contactError: { state: true },
      sessionExpired: { state: true },
      sessionNotice: { state: true }
    };

    constructor() {
      super();
      this.chatOpen = false;
      this.quickActionsOpen = false;
      this.messageItems = [buildWelcomeHTML()];
      this.attachmentPreview = null;
      this.progressKind = null;
      this.progressStatus = "Đang tìm kiếm thông tin mẫu trang phục...";
      this.sending = false;
      this.resetting = false;
      this.historyPending = false;
      this.serverStatus = "checking";
      this.contactFormVisible = false;
      this.contactSubmitting = false;
      this.contactError = "";
      this.sessionExpired = false;
      this.sessionNotice = "";
      this._readinessRequest = null;
      this._readinessInterval = null;
      this._handleVisibilityChange = () => {
        if (document.visibilityState === "visible") this.checkServerReadiness();
      };
    }

    connectedCallback() {
      super.connectedCallback();
      document.addEventListener("visibilitychange", this._handleVisibilityChange);
      this._readinessInterval = window.setInterval(() => {
        if (document.visibilityState === "visible") this.checkServerReadiness();
      }, SERVER_READINESS_POLL_MS);
      this.checkServerReadiness();
    }

    disconnectedCallback() {
      document.removeEventListener("visibilitychange", this._handleVisibilityChange);
      window.clearInterval(this._readinessInterval);
      this._readinessInterval = null;
      this._readinessRequest?.controller.abort();
      this._readinessRequest = null;
      super.disconnectedCallback();
    }

    checkServerReadiness() {
      if (this._readinessRequest) return this._readinessRequest.promise;

      const controller = new AbortController();
      const request = { controller, promise: null };
      this._readinessRequest = request;
      const timeout = window.setTimeout(() => controller.abort(), SERVER_READINESS_TIMEOUT_MS);

      request.promise = (async () => {
        try {
          const response = await fetch(`${apiBaseUrl}/api/v1/ready`, {
            cache: "no-store",
            signal: controller.signal
          });
          const data = response.ok ? await response.json() : null;
          if (this.isConnected && this._readinessRequest === request) {
            this.serverStatus = response.ok && data?.status === "ready" ? "online" : "offline";
          }
        } catch (_) {
          if (this.isConnected && this._readinessRequest === request) {
            this.serverStatus = "offline";
          }
        } finally {
          window.clearTimeout(timeout);
          if (this._readinessRequest === request) this._readinessRequest = null;
        }
      })();
      return request.promise;
    }

    // Keep existing rw-* styles and third-party embed CSS working without a build step.
    createRenderRoot() {
      return this;
    }

    renderProgress() {
      if (!this.progressKind) return nothing;
      return html`
        <div id=${this.progressKind === "visual" ? "rw-visual-progress" : "rw-typing"}
          class=${this.progressKind === "visual" ? "rw-typing-wrap rw-visual-progress-wrap" : "rw-typing-wrap"}>
          <div class="rw-bot-icon" aria-hidden="true">${unsafeHTML(buildMascotIconHTML(true))}</div>
          ${this.progressKind === "visual" ? html`
            <div class="rw-visual-progress-bubble" role="status">
              <div class="rw-progress-spinner" aria-hidden="true"></div>
              <div class="rw-progress-text-wrap">
                <span id="rw-progress-status" class="rw-progress-status-text">${this.progressStatus}</span>
                <span class="rw-progress-subtext">Mình đang kiểm tra mẫu cho bạn</span>
              </div>
            </div>
          ` : html`
            <div class="rw-typing" role="status" aria-label="${ASSISTANT_DISPLAY_NAME} đang trả lời">
              <div class="rw-typing-dot"></div><div class="rw-typing-dot"></div><div class="rw-typing-dot"></div>
            </div>
          `}
        </div>
      `;
    }

    renderQuickActionButtons() {
      return QUICK_ACTIONS.map((item) => html`
        <button type="button"
          class="rw-quick-action"
          data-action=${item.action || nothing}
          data-query=${item.query || nothing}
          data-display-text=${item.displayText || nothing}
          ?disabled=${this.sending || this.historyPending || this.sessionExpired}>
          ${item.label}
        </button>
      `);
    }

    renderContactForm() {
      if (!this.contactFormVisible) return nothing;
      return html`
        <form class="rw-contact-card" id="rw-contact-form" aria-label="Để lại thông tin tư vấn">
          <div class="rw-contact-heading">
            <div><strong>Để Rentzy hỗ trợ bạn tiếp nhé</strong>
              <p>Để lại số điện thoại để bộ phận chăm sóc khách hàng xem nhu cầu bạn vừa trao đổi và liên hệ lại. Bạn vẫn có thể tiếp tục chat.</p>
            </div>
            <button type="button" class="rw-contact-dismiss" id="rw-contact-dismiss" aria-label="Bỏ qua lời mời"
              ?disabled=${this.contactSubmitting || this.sessionExpired}>×</button>
          </div>
          <label class="rw-contact-label" for="rw-contact-phone">Số điện thoại <span aria-hidden="true">*</span></label>
          <input id="rw-contact-phone" name="phone" type="tel" inputmode="tel" autocomplete="tel"
            required placeholder="09xx xxx xxx" ?disabled=${this.contactSubmitting || this.sessionExpired} />
          <div class="rw-contact-optional">
            <div><label class="rw-contact-label" for="rw-contact-name">Tên (tùy chọn)</label>
              <input id="rw-contact-name" name="name" type="text" autocomplete="name" maxlength="80" placeholder="Tên của bạn" ?disabled=${this.contactSubmitting || this.sessionExpired} /></div>
            <div><label class="rw-contact-label" for="rw-contact-email">Email (tùy chọn)</label>
              <input id="rw-contact-email" name="email" type="email" autocomplete="email" placeholder="Email" ?disabled=${this.contactSubmitting || this.sessionExpired} /></div>
          </div>
          ${this.contactError ? html`<p class="rw-contact-error" role="alert">${this.contactError}</p>` : nothing}
          <div class="rw-contact-actions">
            <button type="button" id="rw-contact-later" ?disabled=${this.contactSubmitting || this.sessionExpired}>Để sau</button>
            <button type="submit" ?disabled=${this.contactSubmitting || this.sessionExpired}>${this.contactSubmitting ? "Đang ghi nhận..." : "Gửi thông tin"}</button>
          </div>
        </form>`;
    }

    render() {
      const serverStatusText = {
        checking: "Đang kiểm tra kết nối",
        online: "Sẵn sàng hỗ trợ",
        offline: "Tạm thời gián đoạn"
      }[this.serverStatus];
      return html`
        <div class="rw-launcher-tooltip" id="rw-tooltip" role="status" title="Nhấn để trò chuyện cùng ${ASSISTANT_DISPLAY_NAME}">
          <div class="rw-tooltip-shimmer" aria-hidden="true"></div>
          <div class="rw-tooltip-body" id="rw-tooltip-body">
            <span class="rw-tooltip-emoji" aria-hidden="true">😍</span>
            <span class="rw-tooltip-text">Chọn đồ cùng mình nhé.</span>
          </div>
          <button class="rw-tooltip-close" id="rw-tooltip-close" type="button" aria-label="Đóng thông báo">×</button>
        </div>
        <button class="rw-launcher-btn" id="rw-launcher" type="button"
          aria-label="Mở ${ASSISTANT_DISPLAY_NAME}" aria-expanded=${String(this.chatOpen)}>
          ${unsafeHTML(buildMascotIconHTML())}
        </button>
        <section class=${[
          this.chatOpen ? "rw-chat-window rw-open" : "rw-chat-window",
          this.sessionExpired ? "rw-session-expired" : ""
        ].filter(Boolean).join(" ")}
          id="rw-window" role="dialog" aria-modal="false"
          aria-label=${ASSISTANT_DISPLAY_NAME} aria-hidden=${String(!this.chatOpen)}>
          <div class="rw-quick-actions-region" id="rw-quick-actions-region">
          <header class="rw-header">
            <div class="rw-header-profile">
              <div class="rw-avatar-wrapper">
                <div class="rw-avatar rw-avatar--animated" aria-hidden="true">${unsafeHTML(buildMascotIconHTML(true))}</div>
                <span class="rw-online-dot rw-online-dot--${this.serverStatus}"
                  aria-hidden="true" title=${serverStatusText}></span>
              </div>
              <div class="rw-header-title"><h4>${ASSISTANT_DISPLAY_NAME}</h4>
                <p>Chọn đồ cùng bạn</p>
                <span class="rw-visually-hidden" role="status" aria-live="polite">${serverStatusText}</span>
              </div>
            </div>
            <div class="rw-header-actions">
              <button id="rw-btn-reset" class=${this.resetting ? "rw-is-loading" : ""} type="button"
                title=${this.resetting ? "Đang làm mới cuộc trò chuyện..." : "Bắt đầu cuộc trò chuyện mới"}
                aria-label=${this.resetting ? "Đang làm mới cuộc trò chuyện" : "Bắt đầu cuộc trò chuyện mới"}
                aria-busy=${String(this.resetting)}
                ?disabled=${this.sending || this.resetting || this.contactSubmitting}>
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M17.65 6.35C16.2 4.9 14.21 4 12 4c-4.42 0-7.99 3.58-7.99 8s3.57 8 7.99 8c3.73 0 6.84-2.55 7.73-6h-2.08c-.82 2.33-3.04 4-5.65 4-3.31 0-6-2.69-6-6s2.69-6 6-6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/></svg>
              </button>
              <button id="rw-btn-close" type="button" title="Đóng chat" aria-label="Đóng cửa sổ tư vấn">
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg>
              </button>
            </div>
          </header>
          </div>
          <main class="rw-messages-body" id="rw-messages" aria-live="polite" aria-relevant="additions">
            ${this.messageItems.map((item) => unsafeHTML(item))}
            ${this.renderProgress()}
            ${this.renderContactForm()}
          </main>
          ${this.sessionNotice ? html`
            <div class="rw-msg rw-msg-error rw-session-banner" role="alert">
              <p>${this.sessionNotice}</p>
              <button
                class=${[
                  "rw-session-action-btn",
                  this.sessionExpired ? "rw-session-action-btn--primary" : "",
                  (this.sessionExpired ? this.resetting : this.historyPending) ? "rw-is-loading" : ""
                ].filter(Boolean).join(" ")}
                id=${this.sessionExpired ? "rw-session-new" : "rw-session-retry"} type="button"
                aria-busy=${String(this.sessionExpired ? this.resetting : this.historyPending)}
                ?disabled=${this.sending || this.resetting || this.contactSubmitting || this.historyPending}>
                ${(this.sessionExpired ? this.resetting : this.historyPending)
                  ? html`<span class="rw-btn-spinner" aria-hidden="true"></span>`
                  : nothing}
                <span>${this.sessionExpired
                  ? (this.resetting ? "Đang tạo cuộc trò chuyện mới..." : "Bắt đầu cuộc trò chuyện mới")
                  : (this.historyPending ? "Đang tải lại lịch sử..." : "Thử tải lại lịch sử")}</span>
              </button>
            </div>` : nothing}
          <div class="rw-footer-container" id="rw-footer-container">
            <div class=${this.quickActionsOpen ? "rw-quick-actions-panel rw-quick-actions-panel--open" : "rw-quick-actions-panel"}
              id="rw-quick-actions-panel" role="region" aria-label="Thao tác nhanh"
              aria-hidden=${String(!this.quickActionsOpen)} ?inert=${!this.quickActionsOpen}>
              <div class="rw-quick-actions-heading">Bạn muốn hỏi gì?</div>
              <div class="rw-quick-actions-list">${this.renderQuickActionButtons()}</div>
            </div>
            ${this.attachmentPreview ? html`
              <div class="rw-attachment-preview" id="rw-attachment-preview">
                <div class="rw-attachment-thumb-box"><img id="rw-attachment-thumb"
                  src=${this.attachmentPreview.url} alt="Ảnh trang phục đính kèm" /></div>
                <div class="rw-attachment-meta">
                  <span class="rw-attachment-name" id="rw-attachment-name">${this.attachmentPreview.name}</span>
                  <span class="rw-attachment-tag">Ảnh mẫu của bạn</span>
                </div>
                <button class="rw-attachment-remove-btn" id="rw-attachment-remove" type="button"
                  aria-label="Xóa ảnh" ?disabled=${this.historyPending || this.sending || this.sessionExpired}>×</button>
              </div>` : nothing}
            <div class="rw-footer">
              <input type="file" id="rw-file-input" accept="image/png,image/jpeg,image/webp,image/jpg" hidden />
              <button class="rw-quick-toggle" id="rw-quick-toggle-mobile"
                type="button" aria-label=${this.quickActionsOpen ? "Đóng thao tác nhanh" : "Mở thao tác nhanh"}
                aria-expanded=${String(this.quickActionsOpen)} aria-controls="rw-quick-actions-panel"
                ?disabled=${this.historyPending || this.contactSubmitting || this.sessionExpired}>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
                  stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 14 6-6 6 6"/></svg>
              </button>
              <button class="rw-attach-btn" id="rw-attach-btn" type="button"
                aria-label="Đính kèm ảnh trang phục" title="Gửi ảnh mẫu"
                ?disabled=${this.historyPending || this.contactSubmitting || this.sessionExpired}>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
                  stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"></path>
                  <circle cx="12" cy="13" r="4"></circle>
                </svg>
              </button>
              <textarea class="rw-input-box" id="rw-input" rows="1" autocomplete="off"
                placeholder=${this.historyPending ? "Đang khôi phục cuộc trò chuyện..." : this.sessionExpired ? "Phiên đã hết hạn — bấm Bắt đầu cuộc trò chuyện mới" : DEFAULT_INPUT_PLACEHOLDER}
                aria-label="Nhập câu hỏi cho ${ASSISTANT_DISPLAY_NAME}"
                ?disabled=${this.historyPending || this.sessionExpired}></textarea>
              <button class="rw-send-btn" id="rw-send" type="button" aria-label="Gửi tin nhắn"
                ?disabled=${this.historyPending || this.contactSubmitting || this.sessionExpired}>
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2.01 21L23 12 2.01 3 2 10l15 2-15 2z"/></svg>
              </button>
            </div>
          </div>
        </section>
      `;
    }
  }

  if (!customElements.get("rentzy-chat-widget")) {
    customElements.define("rentzy-chat-widget", RentzyChatWidget);
  }

  async function createLitWidgetDOM() {
    if (document.getElementById("rentzy-widget-root")) return;
    const root = document.createElement("rentzy-chat-widget");
    root.id = "rentzy-widget-root";
    document.body.appendChild(root);
    await root.updateComplete;
    setupEventListeners();

    const isDismissed = sessionStorage.getItem("rentzy_tooltip_dismissed") === "true";
    if (!isDismissed) {
      setTimeout(() => {
        const tooltipEl = document.getElementById("rw-tooltip");
        if (tooltipEl && !isOpen) tooltipEl.classList.add("rw-show");
      }, 1200);
      tooltipTimer = window.setTimeout(hideTooltip, 35000);
    }
  }

  function widgetRoot() {
    return document.getElementById("rentzy-widget-root");
  }

  function appendRenderedMessage(markup) {
    const root = widgetRoot();
    if (!root) return;
    root.messageItems = [...root.messageItems, markup];
    root.updateComplete.then(scrollToBottom);
  }

  function resetRenderedMessages() {
    const root = widgetRoot();
    if (root) root.messageItems = [buildWelcomeHTML()];
  }

  function setSending(value) {
    isSending = value;
    const root = widgetRoot();
    if (root) root.sending = value;
  }

  /* Chat history rendering is retained for future explicit restore flows. */
  function renderChatHistoryMessages(historyList) {
    const root = widgetRoot();
    if (!root || !Array.isArray(historyList) || historyList.length === 0) return;

    root.messageItems = [];

    historyList.forEach((msg, idx) => {
      if (msg.role === "user") {
        let displayText = msg.content || "";
        const isPlaceholder = !displayText || displayText === "[Đã gửi một hình ảnh trang phục]" || displayText === "Tìm trang phục tương tự mẫu này";
        if (isPlaceholder) {
          displayText = "Người dùng đã gửi 1 ảnh";
        }
        const grouped = idx > 0 && historyList[idx - 1]?.role === "user";
        appendUserMessage(displayText, null, { grouped });
      } else if (msg.role === "assistant") {
        appendBotResponse({
          reply_message: msg.content,
          reply_segments: Array.isArray(msg.segments) && msg.segments.length > 0 ? msg.segments : undefined,
          suggested_options: msg.suggested_options || [],
          products: msg.products || []
        });
      }
    });

    scrollToBottom();
  }

  function loadChatHistoryIfNeeded() {
    if (sessionExpired) {
      const error = new Error("Session expired");
      error.code = "session_invalid";
      return Promise.reject(error);
    }
    if (historyLoaded) return Promise.resolve(true);
    if (historyLoadPromise) return historyLoadPromise;
    const root = widgetRoot();
    if (root) root.historyPending = true;
    historyLoadPromise = (async () => {
      if (!SESSION_ID || !SESSION_TOKEN) await createSecureSession();
      const sessionAtStart = SESSION_ID;
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), CHAT_HISTORY_REQUEST_TIMEOUT_MS);
      try {
        const response = await fetch(`${apiBaseUrl}/api/v1/chat/history/${sessionAtStart}`, {
          headers: { "X-Rentzy-Session-Token": SESSION_TOKEN },
          cache: "no-store", signal: controller.signal
        });
        const data = await readApiResponse(response);
        if (!Array.isArray(data.chat_history)) throw new Error("Invalid history response");
        if (SESSION_ID !== sessionAtStart) return false;
        if (data.chat_history.length > 0) renderChatHistoryMessages(data.chat_history);
        historyLoaded = true;
        if (root) root.sessionNotice = "";
        return true;
      } finally {
        clearTimeout(timeout);
      }
    })().catch((error) => {
      const message = sessionFailureMessage(error, "Chưa tải được lịch sử. Phiên và nội dung bạn nhập vẫn được giữ; bạn thử lại nhé.");
      if (root && !sessionExpired) root.sessionNotice = message;
      throw error;
    }).finally(() => {
      historyLoadPromise = null;
      if (root) root.historyPending = false;
    });
    return historyLoadPromise;
  }

  function ensureSessionReady() {
    return loadChatHistoryIfNeeded();
  }

  async function fetchChatHistorySnapshot() {
    const controller = new AbortController();
    const timeoutId = setTimeout(
      () => controller.abort(),
      CHAT_HISTORY_REQUEST_TIMEOUT_MS
    );
    try {
      const response = await fetch(`${apiBaseUrl}/api/v1/chat/history/${SESSION_ID}`, {
        cache: "no-store",
        headers: { "X-Rentzy-Session-Token": SESSION_TOKEN },
        signal: controller.signal
      });
      if (!response.ok) return null;
      const data = await response.json();
      return Array.isArray(data.chat_history) ? data.chat_history : null;
    } catch (_) {
      return null;
    } finally {
      clearTimeout(timeoutId);
    }
  }

  function getLatestAssistantAfter(historyList, startIndex) {
    if (!Array.isArray(historyList) || !Number.isInteger(startIndex)) return null;
    for (let index = historyList.length - 1; index >= startIndex; index--) {
      const message = historyList[index];
      if (message && message.role === "assistant" && message.content) {
        return message;
      }
    }
    return null;
  }

  async function recoverVisualSearchFromHistory(baselineMessageCount) {
    if (!Number.isInteger(baselineMessageCount)) return null;

    const deadline = Date.now() + VISUAL_SEARCH_RECOVERY_WINDOW_MS;
    while (Date.now() < deadline) {
      const history = await fetchChatHistorySnapshot();
      const recovered = getLatestAssistantAfter(history, baselineMessageCount);
      if (recovered) {
        return {
          reply_message: recovered.content,
          reply_segments: Array.isArray(recovered.segments) && recovered.segments.length > 0 ? recovered.segments : undefined,
          suggested_options: recovered.suggested_options || [],
          products: recovered.products || []
        };
      }
      await new Promise((resolve) => setTimeout(resolve, VISUAL_SEARCH_RECOVERY_POLL_MS));
    }
    return null;
  }

  /* ============================================================
     EVENT LISTENERS SETUP
     ============================================================ */

  function closeQuickActions(restoreFocus = false) {
    const root = widgetRoot();
    if (!root || !root.quickActionsOpen) return;
    root.quickActionsOpen = false;
    if (restoreFocus) {
      root.updateComplete.then(() => {
        document.getElementById("rw-quick-toggle-mobile")?.focus();
      });
    }
  }

  function isInteractionLocked() {
    const root = widgetRoot();
    return Boolean(sessionExpired || root?.sessionExpired || root?.historyPending);
  }

  function openQuickActions() {
    const root = widgetRoot();
    if (!root || isInteractionLocked()) return;
    root.quickActionsOpen = true;
  }

  function toggleQuickActions() {
    const root = widgetRoot();
    if (!root) return;
    if (root.quickActionsOpen) {
      closeQuickActions();
      return;
    }
    if (isInteractionLocked()) return;
    openQuickActions();
  }

  function handleQuickActionClick(button) {
    const root = widgetRoot();
    if (root?.historyPending || root?.contactSubmitting || root?.sessionExpired) return;
    const focusCameFromKeyboard = button.matches(":focus-visible");
    const action = button.dataset.action;
    const query = button.dataset.query;
    closeQuickActions();

    if (action) {
      sendClientAction(action, button.dataset.displayText || button.textContent.trim());
    } else if (query) {
      sendMessage(query);
    }

    if (focusCameFromKeyboard) {
      widgetRoot()?.updateComplete.then(() => document.getElementById("rw-input")?.focus());
    }
  }

  function setupEventListeners() {
    const launcher = document.getElementById("rw-launcher");
    const closeBtn = document.getElementById("rw-btn-close");
    const resetBtn = document.getElementById("rw-btn-reset");
    const sendBtn = document.getElementById("rw-send");
    const input = document.getElementById("rw-input");
    const attachBtn = document.getElementById("rw-attach-btn");
    const fileInput = document.getElementById("rw-file-input");
    const tooltip = document.getElementById("rw-tooltip");
    const tooltipClose = document.getElementById("rw-tooltip-close");

    if (launcher) launcher.addEventListener("click", toggleChat);
    if (closeBtn) closeBtn.addEventListener("click", closeChat);
    if (resetBtn) resetBtn.addEventListener("click", resetChat);
    if (sendBtn) sendBtn.addEventListener("click", handleSend);

    if (attachBtn && fileInput) {
      attachBtn.addEventListener("click", () => {
        if (isInteractionLocked() || widgetRoot()?.contactSubmitting) return;
        fileInput.click();
      });
      fileInput.addEventListener("change", handleFileSelected);
    }

    const root = widgetRoot();
    if (root) {
      root.addEventListener("click", (event) => {
        if (event.target.closest("#rw-session-new")) { resetChat(); return; }
        if (event.target.closest("#rw-session-retry")) {
          loadChatHistoryIfNeeded().catch(() => {});
          return;
        }
        if (event.target.closest("#rw-contact-dismiss, #rw-contact-later")) {
          dismissContactForm();
          return;
        }
        if (event.target.closest(".rw-quick-toggle")) {
          toggleQuickActions();
          return;
        }
        const quickAction = event.target.closest(".rw-quick-action");
        if (quickAction) {
          handleQuickActionClick(quickAction);
          return;
        }
        if (event.target.closest("#rw-attachment-remove")) {
          if (!isInteractionLocked() && !widgetRoot()?.sending) clearSelectedImage();
        }
      });
      root.addEventListener("submit", (event) => {
        if (event.target.id === "rw-contact-form") {
          event.preventDefault();
          submitContactForm(event.target);
        }
      });
    }

    const quickPanel = document.getElementById("rw-quick-actions-panel");
    if (quickPanel) {
      let touchStartY = null;
      quickPanel.addEventListener("touchstart", (event) => {
        touchStartY = event.touches[0]?.clientY ?? null;
      }, { passive: true });
      quickPanel.addEventListener("touchend", (event) => {
        if (touchStartY !== null && event.changedTouches[0]?.clientY - touchStartY > 48) closeQuickActions();
        touchStartY = null;
      }, { passive: true });
    }

    document.addEventListener("pointerdown", (event) => {
      if (!root?.quickActionsOpen) return;
      if (!event.target.closest("#rw-quick-actions-panel, .rw-quick-toggle")) {
        closeQuickActions();
      }
    });

    if (input) {
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
          event.preventDefault();
          handleSend();
        }
      });
      input.addEventListener("input", () => {
        autoResize(input);
        lastInputActivityMs = Date.now();
      });

      // Cho phép paste ảnh trực tiếp từ clipboard vào ô chat hoặc bất kỳ đâu trong khung chat
      function handleClipboardPaste(event) {
        if (isInteractionLocked() || widgetRoot()?.contactSubmitting) return;
        const items = (event.clipboardData || window.clipboardData)?.items;
        if (items) {
          for (let i = 0; i < items.length; i++) {
            if (items[i].type && items[i].type.startsWith("image/")) {
              const file = items[i].getAsFile();
              if (file) {
                event.preventDefault();
                processImageFile(file);
                break;
              }
            }
          }
        }
      }

      input.addEventListener("paste", handleClipboardPaste);
      const chatWindow = document.getElementById("rw-window");
      if (chatWindow) {
        chatWindow.addEventListener("paste", handleClipboardPaste);
      }
    }

    if (tooltip) {
      tooltip.addEventListener("click", (event) => {
        if (event.target.closest("#rw-tooltip-close")) return;
        openChat();
      });

      tooltip.addEventListener("mouseenter", () => {
        if (tooltipTimer) {
          clearTimeout(tooltipTimer);
          tooltipTimer = null;
        }
      });
    }

    if (tooltipClose) {
      tooltipClose.addEventListener("click", (event) => {
        event.stopPropagation();
        event.preventDefault();
        hideTooltip();
        sessionStorage.setItem("rentzy_tooltip_dismissed", "true");
      });
    }

    const messages = document.getElementById("rw-messages");
    if (messages) {
      messages.addEventListener("click", handleMessagesClick);
    }

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && document.getElementById("rw-knowledge-lightbox")) {
        closeKnowledgeLightbox();
        return;
      }
      if (event.key === "Escape" && isOpen) {
        if (root?.quickActionsOpen) {
          closeQuickActions(true);
          return;
        }
        closeChat();
      }
    });
  }


  function handleMessagesClick(event) {
    const assetCard = event.target.closest(".rw-knowledge-asset-card");
    if (assetCard) {
      const url = assetCard.getAttribute("data-knowledge-src");
      const title = assetCard.getAttribute("data-knowledge-title") || "Tài liệu Rentzy";
      if (url) openKnowledgeLightbox(url, title);
      return;
    }

    const uploadHero = event.target.closest("#rw-welcome-upload-hero");
    if (uploadHero) {
      if (isInteractionLocked() || widgetRoot()?.contactSubmitting) return;
      const fileInput = document.getElementById("rw-file-input");
      if (fileInput) fileInput.click();
      return;
    }

    const pillBtn = event.target.closest(".rw-pill-btn");
    if (pillBtn && !isSending) {
      if (isInteractionLocked() || widgetRoot()?.contactSubmitting) return;
      if (pillBtn.dataset.action === "upload_image") {
        const fileInput = document.getElementById("rw-file-input");
        if (fileInput) fileInput.click();
        return;
      }
      const opt = pillBtn.dataset.opt || pillBtn.dataset.raw;
      if (opt) {
        sendMessage(opt);
      }
      return;
    }
  }

  /* ============================================================
     FILE UPLOAD & VISUAL SEARCH HANDLERS
     ============================================================ */

  function handleFileSelected(event) {
    const file = event.target.files && event.target.files[0];
    if (file) {
      processImageFile(file);
    }
  }

  function processImageFile(file) {
    if (isInteractionLocked() || widgetRoot()?.contactSubmitting) return;
    if (!file.type || !["image/png", "image/jpeg", "image/webp"].includes(file.type)) {
      alert("Vui lòng chọn tệp hình ảnh hợp lệ (PNG, JPG, WEBP).");
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      alert("Dung lượng hình ảnh quá lớn (tối đa 5MB).");
      return;
    }

    selectedImageFile = file;

    const reader = new FileReader();
    reader.onload = (e) => {
      if (selectedImageFile !== file) return;
      selectedImageDataUrl = e.target.result;
      const root = widgetRoot();
      if (root) root.attachmentPreview = { url: selectedImageDataUrl, name: file.name };
      const input = document.getElementById("rw-input");
      input?.focus();
    };
    reader.readAsDataURL(file);
  }

  function clearSelectedImage() {
    selectedImageFile = null;
    selectedImageDataUrl = null;
    const fileInput = document.getElementById("rw-file-input");
    if (fileInput) fileInput.value = "";
    const root = widgetRoot();
    if (root) root.attachmentPreview = null;
  }

  /* ============================================================
     TOOLTIP HIDE
     ============================================================ */

  function hideTooltip() {
    if (tooltipTimer) {
      clearTimeout(tooltipTimer);
      tooltipTimer = null;
    }
    const tooltip = document.getElementById("rw-tooltip");
    if (tooltip) {
      tooltip.classList.remove("rw-show");
    }
  }

  /* ============================================================
     AUTO RESIZE INPUT
     ============================================================ */

  function autoResize(element) {
    element.style.height = "36px";
    const height = Math.min(element.scrollHeight, 80);
    element.style.height = `${height}px`;
  }

  function flushActiveBotDelivery() {
    if (activeBotDelivery && typeof activeBotDelivery.flush === "function") {
      activeBotDelivery.flush();
    }
  }

  function clearPendingBurst() {
    if (burstTimerId) {
      clearTimeout(burstTimerId);
      burstTimerId = null;
    }
    burstDeadlineMs = 0;
    burstBuffer = [];
    const waiters = burstWaiters.splice(0);
    waiters.forEach((waiter) => waiter.resolve());
  }

  function enqueueQueueJob(executor) {
    return new Promise((resolve, reject) => {
      requestQueue.push({ executor, resolve, reject });
      drainRequestQueue();
    });
  }

  async function drainRequestQueue() {
    if (queueRunning) return;
    queueRunning = true;
    setSending(true);
    try {
      while (requestQueue.length > 0) {
        const job = requestQueue.shift();
        try {
          const result = await job.executor();
          job.resolve(result);
        } catch (err) {
          job.reject(err);
        }
      }
    } finally {
      queueRunning = false;
      setSending(false);
    }
  }

  function flushBurstBuffer() {
    if (burstTimerId) {
      clearTimeout(burstTimerId);
      burstTimerId = null;
    }
    burstDeadlineMs = 0;
    const items = burstBuffer.splice(0);
    const waiters = burstWaiters.splice(0);
    if (items.length === 0) {
      waiters.forEach((waiter) => waiter.resolve());
      return Promise.resolve();
    }
    const texts = items.map((item) => item.text);
    const payload = texts.length > 1
      ? { message: texts.join("\n"), burst_messages: texts }
      : { message: texts[0] };
    const promise = enqueueQueueJob(() => executeChatRequest(payload, texts[texts.length - 1], items));
    promise.then(
      (res) => waiters.forEach((waiter) => waiter.resolve(res)),
      (err) => waiters.forEach((waiter) => waiter.reject(err))
    );
    return promise;
  }

  function onBurstTimerTick() {
    burstTimerId = null;
    const inputEl = document.getElementById("rw-input");
    const hasDraftInBox = Boolean(inputEl && inputEl.value.trim().length > 0);
    const recentlyTyped = lastInputActivityMs > 0 && (Date.now() - lastInputActivityMs) < BURST_TYPING_CHECK_MS;
    if ((hasDraftInBox || recentlyTyped) && Date.now() < burstDeadlineMs && burstBuffer.length < BURST_MAX_MESSAGES) {
      scheduleBurstFlush();
      return;
    }
    flushBurstBuffer();
  }

  function scheduleBurstFlush() {
    if (burstTimerId) {
      clearTimeout(burstTimerId);
      burstTimerId = null;
    }
    const remainingToMax = Math.max(0, burstDeadlineMs - Date.now());
    const delay = Math.min(BURST_IDLE_DEBOUNCE_MS, remainingToMax);
    burstTimerId = window.setTimeout(onBurstTimerTick, delay);
  }

  function enqueueUserTextBurst(text) {
    if (!text) return Promise.resolve();
    flushActiveBotDelivery();
    const input = document.getElementById("rw-input");
    if (input) {
      input.value = "";
      input.style.height = "36px";
    }
    lastInputActivityMs = 0;

    const optimisticIndex = appendUserMessage(text, null, { grouped: burstBuffer.length > 0 });
    burstBuffer.push({ text, optimisticIndex });
    if (burstBuffer.length === 1) {
      burstDeadlineMs = Date.now() + BURST_MAX_WAIT_MS;
    }
    const promise = new Promise((resolve, reject) => {
      burstWaiters.push({ resolve, reject });
    });
    if (burstBuffer.length >= BURST_MAX_MESSAGES) {
      flushBurstBuffer();
    } else {
      scheduleBurstFlush();
    }
    return promise;
  }

  function handleSend() {
    const input = document.getElementById("rw-input");
    const text = input ? input.value.trim() : "";
    const root = widgetRoot();

    if ((!text && !selectedImageFile) || root?.historyPending || root?.contactSubmitting || root?.sessionExpired) return;

    closeQuickActions();

    if (selectedImageFile) {
      flushBurstBuffer();
      const fileToSend = selectedImageFile;
      const dataUrlToSend = selectedImageDataUrl;
      sendVisualSearch(fileToSend, text, dataUrlToSend);
    } else {
      enqueueUserTextBurst(text);
    }
  }

  /* ============================================================
     OPEN / CLOSE CHAT WIDGET
     ============================================================ */

  function toggleChat() {
    if (isOpen) {
      closeChat();
    } else {
      openChat();
    }
  }

  function openChat() {
    isOpen = true;

    const root = widgetRoot();
    if (!root) return;
    root.classList.add("rw-is-open");
    root.chatOpen = true;
    root.checkServerReadiness();

    hideTooltip();
    window.setTimeout(() => {
      const input = document.getElementById("rw-input");
      if (input && !input.disabled) {
        input.focus();
      } else if (sessionExpired || root.sessionExpired) {
        document.getElementById("rw-session-new")?.focus();
      }
    }, 180);
  }

  function closeChat() {
    isOpen = false;

    closeQuickActions();

    const root = widgetRoot();
    const launcher = document.getElementById("rw-launcher");
    if (!root || !launcher) return;
    root.classList.remove("rw-is-open");
    root.chatOpen = false;

    launcher.focus();
  }

  /* ============================================================
     RESET CHAT HISTORY
     ============================================================ */

  async function resetChat() {
    const rootAtStart = widgetRoot();
    if (isSending || queueRunning || rootAtStart?.resetting || rootAtStart?.contactSubmitting) return;

    flushActiveBotDelivery();
    clearPendingBurst();
    closeQuickActions();
    if (rootAtStart) rootAtStart.resetting = true;
    setSending(true);

    try {
      if (sessionExpired) {
        // An explicit click is the only way to replace an expired capability.
        await createSecureSession();
      } else {
        await ensureSessionReady();
        const response = await fetch(`${apiBaseUrl}/api/v1/chat/reset`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json", Accept: "application/json",
            "X-Rentzy-Session-Token": SESSION_TOKEN
          },
          body: JSON.stringify({ session_id: SESSION_ID })
        });
        const data = await readApiResponse(response);
        if (!data.session_id || !data.session_token) throw new Error("Invalid reset response");
        storeSessionCredentials(data);
      }
      sessionExpired = false;
      historyLoaded = true;
      historyLoadPromise = null;

      clearSelectedImage();
      resetRenderedMessages();
      const currentRoot = widgetRoot();
      if (currentRoot) {
        currentRoot.contactFormVisible = false;
        currentRoot.contactError = "";
        currentRoot.sessionExpired = false;
        currentRoot.sessionNotice = "";
      }

      const input = document.getElementById("rw-input");
      if (input) {
        input.value = "";
        input.style.height = "36px";
        input.focus();
      }
    } catch (error) {
      console.warn("[RentzyWidget:ResetFailed]", error);
      appendServiceError(sessionFailureMessage(error, "Chưa xác nhận được việc làm mới. Nội dung cũ vẫn được giữ; bạn thử lại sau nhé."));
    } finally {
      const currentRoot = widgetRoot();
      if (currentRoot) currentRoot.resetting = false;
      setSending(false);
    }
  }

  /* ============================================================
     SCROLL STREAM
     ============================================================ */

  function scrollToBottom() {
    const container = document.getElementById("rw-messages");
    if (!container) return;

    requestAnimationFrame(() => {
      container.scrollTop = container.scrollHeight;
    });
  }

  /* ============================================================
     APPEND USER MESSAGE
     ============================================================ */

  function appendUserMessage(text, imageSrc, options = {}) {
    const root = widgetRoot();
    const index = root ? root.messageItems.length : null;
    const groupedClass = options?.grouped ? " rw-msg-grouped" : "";
    const imgPreviewHtml = imageSrc
      ? `<div class="rw-user-img-preview"><img src="${esc(imageSrc)}" alt="Ảnh trang phục đã gửi" /></div>`
      : "";
    const textHtml = text ? `<div>${esc(text)}</div>` : "";

    appendRenderedMessage(`
      <div class="rw-msg rw-msg-user${groupedClass}">
      <div class="rw-msg-content">
        <div class="rw-msg-bubble">
          ${imgPreviewHtml}
          ${textHtml}
        </div>
        <span class="rw-msg-time">${now()}</span>
      </div>
      </div>
    `);
    return index;
  }

  /* ============================================================
     TYPING INDICATOR
     ============================================================ */

  function showTyping() {
    const root = widgetRoot();
    if (!root) return;
    root.progressKind = "typing";
    root.updateComplete.then(scrollToBottom);
  }

  function hideTyping() {
    const root = widgetRoot();
    if (root && root.progressKind === "typing") root.progressKind = null;
  }

  let visualProgressTimer = null;

  function showVisualProgress() {
    const root = widgetRoot();
    if (!root) return;
    hideVisualProgress();
    root.progressStatus = "Đang tìm kiếm thông tin mẫu trang phục...";
    root.progressKind = "visual";
    root.updateComplete.then(scrollToBottom);

    const startTime = Date.now();
    const steps = [
      { at: 3000, text: "Đang nhận diện phom dáng và thương hiệu thiết kế..." },
      { at: 9000, text: "Đang đối chiếu trang phục với tủ đồ Rentzy..." },
      { at: 18000, text: "Đang kiểm tra tính sẵn có và mức giá thuê tốt nhất..." },
      { at: 30000, text: "Hệ thống đang hoàn tất kết quả tư vấn cho Nàng..." },
    ];

    let currentStep = 0;
    visualProgressTimer = setInterval(() => {
      const elapsed = Date.now() - startTime;
      while (currentStep < steps.length && elapsed >= steps[currentStep].at) {
        if (root.progressKind === "visual") root.progressStatus = steps[currentStep].text;
        currentStep++;
      }
    }, 1000);
  }

  function hideVisualProgress() {
    if (visualProgressTimer) {
      clearInterval(visualProgressTimer);
      visualProgressTimer = null;
    }
    const root = widgetRoot();
    if (root && root.progressKind === "visual") root.progressKind = null;
  }

  /* ============================================================
     APPEND BOT RESPONSE (WITH PRODUCT CARDS SUPPORT)
     ============================================================ */

  function appendServiceError(message = "Không tạo được câu trả lời. Vui lòng thử lại.") {
    hideVisualProgress();
    hideTyping();
    appendRenderedMessage(`<div class="rw-msg rw-msg-error" role="alert">${esc(message)}</div>`);
  }

  function resolveAvailabilityStatus(product) {
    if (product?.availability_status === "coming_soon" || product?.is_coming === true) {
      return "coming_soon";
    }
    if (product?.availability_status === "available" || product?.is_coming === false) {
      return "available";
    }
    return null;
  }

  function renderAvailabilityBadge(product) {
    const status = resolveAvailabilityStatus(product);
    if (!status) return "";
    const label = status === "coming_soon" ? "Hàng sắp về" : "Có sẵn";
    return `<div class="rw-product-availability-row"><span class="rw-product-availability rw-availability-${status}">${label}</span></div>`;
  }

  function renderProductCard(p, { isRecommendation = false } = {}) {
    const rentalPrice = Number(p.rental_price);
    const hasRentalPrice = p.rental_price != null && Number.isFinite(rentalPrice) && rentalPrice >= 0;
    const priceFormatted = hasRentalPrice ? `${rentalPrice.toLocaleString("vi-VN")}đ` : "Xem giá";
    const sizes = Array.isArray(p.available_sizes) && p.available_sizes.length > 0
      ? p.available_sizes.join(", ")
      : null;
    const detailUrl = safeHttpUrl(p.product_detail_url, "https://rentzy.vn");
    const imgUrl = safeHttpUrl(p.primary_image_url);
    const availabilityStatus = resolveAvailabilityStatus(p);
    const availabilityHtml = renderAvailabilityBadge(p);
    const cardClasses = [
      "rw-product-card",
      isRecommendation ? "rw-recommendation-card" : "",
      availabilityStatus === "coming_soon" ? "rw-product-card--coming" : "",
    ].filter(Boolean).join(" ");

    let badgeText = "Gợi ý tham khảo";
    let badgeClass = "rw-product-match-badge rw-recommendation-badge";
    if (!isRecommendation) {
      const scorePercent = p.similarity_score ? Math.round(p.similarity_score * 100) : null;
      badgeText = p.match_type === "exact"
        ? (scorePercent !== null ? `${scorePercent}% khớp mẫu` : "Đúng mẫu")
        : (scorePercent !== null ? `${scorePercent}% tương đồng` : "Mẫu tương tự");
      badgeClass = "rw-product-match-badge";
    }
    const reasonHtml = isRecommendation
      ? `<div class="rw-product-reason">${esc(p.recommendation_reason || "Thiết kế khác tại Rentzy")}</div>`
      : "";

    return `
      <div class="${cardClasses}">
        <div class="rw-product-img-wrap">
          <img src="${esc(imgUrl)}" alt="${esc(p.name)}" class="rw-product-img" loading="lazy" />
          <span class="${badgeClass}">${esc(badgeText)}</span>
        </div>
        <div class="rw-product-details">
          <h4 class="rw-product-title" title="${esc(p.name)}">${esc(p.name)}</h4>
          ${availabilityHtml}
          <div class="rw-product-meta">
            <span class="rw-product-price">${priceFormatted}</span>
            ${sizes ? `<span class="rw-product-size">Size: ${esc(sizes)}</span>` : ""}
          </div>
          ${reasonHtml}
          <a href="${esc(detailUrl)}" target="_blank" rel="noopener noreferrer" class="rw-product-link-btn">
            Xem chi tiết ↗
          </a>
        </div>
      </div>
    `;
  }

  function resolveVisualMeta(data) {
    const visualResultLabels = {
      exact_match: "Đã tìm thấy đúng sản phẩm Rentzy",
      similar_match: "Sản phẩm tương tự tại Rentzy",
      no_confident_match: "Chưa tìm thấy kết quả đủ tin cậy",
    };
    const visualResultType = Object.prototype.hasOwnProperty.call(
      visualResultLabels,
      data.visual_result_type
    ) ? data.visual_result_type : null;
    const visualSearchIssue = data.visual_search_issue;
    const visualResultLabel = visualSearchIssue === "verification_unavailable"
      ? "Chưa xác nhận được mẫu · Gợi ý sản phẩm tương tự"
      : visualSearchIssue
        ? "Tìm kiếm hình ảnh tạm gián đoạn"
        : visualResultType
          ? visualResultLabels[visualResultType]
          : "";
    return { visualResultType, visualResultLabel };
  }

  function stripVisualHeading(messageText, visualResultLabel) {
    let text = String(messageText || "");
    const markdownHeading = visualResultLabel ? `**${visualResultLabel}**` : "";
    if (markdownHeading && text.trimStart().startsWith(markdownHeading)) {
      const headingOffset = text.indexOf(markdownHeading);
      text = text
        .slice(0, headingOffset)
        .concat(text.slice(headingOffset + markdownHeading.length))
        .trimStart();
    }
    return text;
  }

  function resolveBotSegments(data, visualResultLabel) {
    const rawSegments = Array.isArray(data.reply_segments)
      ? data.reply_segments.map((seg) => String(seg || "").trim()).filter(Boolean)
      : [];
    const baseSegments = rawSegments.length > 0
      ? rawSegments
      : [String(data.reply_message || "").trim()];
    return baseSegments.map((seg, idx) => (idx === 0 ? stripVisualHeading(seg, visualResultLabel) : seg));
  }

  function resolveSegmentAttachments(data, segCount) {
    const fallbackAll = ["products", "knowledge_assets", "suggested_options", "actions", "contact_form"];
    const provided = Array.isArray(data.reply_segment_attachments) ? data.reply_segment_attachments : null;
    if (!provided || provided.length !== segCount) {
      return Array.from({ length: segCount }, (_, idx) => (idx === segCount - 1 ? fallbackAll : []));
    }
    const normalized = provided.map((entry) => (Array.isArray(entry) ? entry : []));
    const covered = new Set(normalized.flat());
    const lastIdx = segCount - 1;
    fallbackAll.forEach((key) => {
      if (!covered.has(key)) normalized[lastIdx].push(key);
    });
    return normalized;
  }

  function buildBotActionsHTML(actions, linkedMapUrls) {
    if (!Array.isArray(actions) || actions.length === 0) return "";
    const allowedActions = actions.filter((action) => action
      && ["upload_image", "call_support", "open_map", "open_zalo"].includes(action.type)
      && !(action.type === "open_map" && linkedMapUrls.has(String(action.url || ""))));
    if (allowedActions.length === 0) return "";
    return `
      <div class="rw-quick-replies rw-message-actions">
        ${allowedActions.map((action) => {
          if (action.type === "call_support") {
            const phone = String(action.phone || "").replace(/\D/g, "");
            if (!phone) return "";
            return `
              <a href="tel:${esc(phone)}" class="rw-contact-badge rw-phone-badge rw-support-phone-action" title="${esc(action.label || "Gọi hotline Rentzy")}">
                <span class="rw-contact-main rw-addr-main">
                  <span class="rw-contact-text rw-addr-text">${esc(action.display_phone || action.phone)}</span>
                </span>
                <span class="rw-contact-hint rw-addr-hint">Gọi hotline Rentzy ↗</span>
              </a>
            `;
          }
          if (action.type === "open_map") {
            const mapUrl = String(action.url || "");
            const isAllowedMapUrl = /^https:\/\/maps\.app\.goo\.gl\/[A-Za-z0-9_-]+$/.test(mapUrl);
            if (!isAllowedMapUrl || !action.address) return "";
            return `
              <a href="${esc(mapUrl)}" target="_blank" rel="noopener noreferrer" class="rw-contact-badge rw-address-badge" title="${esc(action.label || "Chỉ đường Google Maps")}">
                <span class="rw-contact-main rw-addr-main">
                  <span class="rw-contact-text rw-addr-text">${esc(action.address)}</span>
                </span>
                <span class="rw-contact-hint rw-addr-hint">${esc(action.label || "Chỉ đường Google Maps")} ↗</span>
              </a>
            `;
          }
          if (action.type === "open_zalo") {
            const zaloUrl = String(action.url || "");
            const isAllowedZaloUrl = /^https:\/\/zalo\.me\/[A-Za-z0-9_-]+$/.test(zaloUrl);
            if (!isAllowedZaloUrl) return "";
            return `
              <div class="rw-sales-banner">
                <div class="rw-sales-text">💬 Liên hệ Rentzy qua Zalo</div>
                <a href="${esc(zaloUrl)}" target="_blank" rel="noopener noreferrer" class="rw-sales-btn">
                  ${esc(action.label || "Chat Zalo")}
                </a>
              </div>
            `;
          }
          return `
            <button
              type="button"
              class="rw-pill-btn rw-action-btn"
              data-action="upload_image"
              title="${esc(action.label || "Gửi ảnh")}"
            >
              <span class="rw-pill-text">${esc(action.label || "📷 Gửi ảnh")}</span>
            </button>
          `;
        }).join("")}
      </div>
    `;
  }

  function appendBotSegment(data, segText, attachmentKeys, options) {
    const { isFirst, isLast, visualResultType, visualResultLabel } = options;
    const keys = new Set(attachmentKeys || []);
    const linkedMapUrls = new Set();
    const text = renderMarkdown(segText, linkedMapUrls);
    const visualResultHtml = isFirst && visualResultLabel
      ? `<div class="rw-visual-result rw-visual-result-${esc(visualResultType || "unavailable")}">${esc(visualResultLabel)}</div>`
      : "";

    let productsHtml = "";
    if (
      keys.has("products") &&
      visualResultType !== "no_confident_match" &&
      Array.isArray(data.products) &&
      data.products.length > 0
    ) {
      productsHtml = `
        <div class="rw-product-cards-carousel">
          ${data.products.map((p) => renderProductCard(p)).join("")}
        </div>
      `;
    }

    let recommendationProductsHtml = "";
    if (
      keys.has("products") &&
      Array.isArray(data.recommendation_products) &&
      data.recommendation_products.length > 0
    ) {
      recommendationProductsHtml = `
        <div class="rw-product-cards-carousel rw-recommendation-cards" aria-label="Sản phẩm tham khảo tại Rentzy">
          ${data.recommendation_products.map((p) => renderProductCard(p, { isRecommendation: true })).join("")}
        </div>
      `;
    }

    const knowledgeAssets = keys.has("knowledge_assets") ? collectKnowledgeAssets(data.sources) : [];
    let knowledgeAssetsHtml = "";
    if (knowledgeAssets.length > 0) {
      knowledgeAssetsHtml = `
        <div class="rw-knowledge-assets" aria-label="Ảnh tài liệu tham khảo">
          <div class="rw-knowledge-assets-label">Tài liệu minh họa tham khảo</div>
          <div class="rw-knowledge-assets-grid">
            ${knowledgeAssets.map((item) => `
              <button
                type="button"
                class="rw-knowledge-asset-card"
                data-knowledge-src="${esc(item.url)}"
                data-knowledge-title="${esc(item.title)}"
                title="Bấm để phóng to: ${esc(item.title)}"
              >
                <img src="${esc(item.url)}" alt="" class="rw-knowledge-asset-thumb" loading="lazy" />
                <span class="rw-knowledge-asset-caption">
                  <span class="rw-knowledge-asset-title">${esc(item.title)}</span>
                  <span class="rw-knowledge-asset-zoom">Phóng to ↗</span>
                </span>
              </button>
            `).join("")}
          </div>
        </div>
      `;
    }

    let optionsHtml = "";
    if (keys.has("suggested_options") && Array.isArray(data.suggested_options) && data.suggested_options.length > 0) {
      optionsHtml = `
        <div class="rw-quick-replies">
          ${data.suggested_options.map((option) => {
            const cleanText = option.replace(/\s*[\(\[](?:upcoming|sắp ra mắt)[\)\]]\s*/gi, "").trim();
            return `
              <button
                type="button"
                class="rw-pill-btn"
                data-opt="${esc(cleanText)}"
                data-raw="${esc(option)}"
                title="${esc(cleanText)}"
              >
                <span class="rw-pill-text">${esc(cleanText)}</span>
              </button>
            `;
          }).join("")}
        </div>
      `;
    }

    const actionsHtml = keys.has("actions") ? buildBotActionsHTML(data.actions, linkedMapUrls) : "";
    const iconHtml = isFirst
      ? `<div class="rw-bot-icon" aria-hidden="true">${buildMascotIconHTML(true)}</div>`
      : `<div class="rw-bot-icon-spacer" aria-hidden="true"></div>`;
    const timeHtml = isLast ? `<span class="rw-msg-time">${now()}</span>` : "";
    const groupedClass = isFirst ? "" : " rw-msg-grouped";

    const hasVisible = Boolean(
      segText || visualResultHtml || knowledgeAssetsHtml || productsHtml || recommendationProductsHtml || optionsHtml || actionsHtml
    );
    if (!hasVisible) return false;

    appendRenderedMessage(`
      <div class="rw-msg rw-msg-bot${groupedClass}">
        ${iconHtml}
        <div class="rw-msg-content">
          <div class="rw-msg-bubble">
            ${visualResultHtml}
            <div class="rw-message-text">${text}</div>
            ${knowledgeAssetsHtml}
            ${productsHtml}
            ${recommendationProductsHtml}
            ${optionsHtml}
            ${actionsHtml}
          </div>
          ${timeHtml}
        </div>
      </div>
    `);
    return true;
  }

  function appendBotResponse(data) {
    hideVisualProgress();
    hideTyping();

    if (!widgetRoot()) return;

    const { visualResultType, visualResultLabel } = resolveVisualMeta(data);
    const segments = resolveBotSegments(data, visualResultLabel);
    const attachmentPlan = resolveSegmentAttachments(data, segments.length);

    let anyRendered = false;
    segments.forEach((segText, idx) => {
      const rendered = appendBotSegment(data, segText, attachmentPlan[idx], {
        isFirst: idx === 0,
        isLast: idx === segments.length - 1,
        visualResultType,
        visualResultLabel,
      });
      if (rendered) anyRendered = true;
    });
    if (data.reply_error && !anyRendered) appendServiceError();
  }

  function computeSegmentDelayMs(segmentText) {
    const length = String(segmentText || "").length;
    return Math.min(SEGMENT_PACING_MAX_MS, Math.max(SEGMENT_PACING_MIN_MS, 450 + Math.round(length * 1.3)));
  }

  async function deliverBotResponsePaced(data) {
    hideVisualProgress();
    hideTyping();
    if (!widgetRoot()) return;

    const { visualResultType, visualResultLabel } = resolveVisualMeta(data);
    const segments = resolveBotSegments(data, visualResultLabel);
    if (segments.length <= 1) {
      appendBotResponse(data);
      return;
    }
    const attachmentPlan = resolveSegmentAttachments(data, segments.length);
    let nextIndex = 0;
    let flushed = false;
    let pacingTimerId = null;
    let resolveStep = null;

    const renderRemaining = () => {
      hideTyping();
      let renderedAny = nextIndex > 0;
      while (nextIndex < segments.length) {
        const rendered = appendBotSegment(data, segments[nextIndex], attachmentPlan[nextIndex], {
          isFirst: nextIndex === 0,
          isLast: nextIndex === segments.length - 1,
          visualResultType,
          visualResultLabel,
        });
        if (rendered) renderedAny = true;
        nextIndex++;
      }
      if (data.reply_error && !renderedAny) appendServiceError();
    };

    const controller = {
      flush() {
        if (flushed) return;
        flushed = true;
        if (pacingTimerId) {
          clearTimeout(pacingTimerId);
          pacingTimerId = null;
        }
        renderRemaining();
        if (resolveStep) {
          const done = resolveStep;
          resolveStep = null;
          done();
        }
      },
    };
    activeBotDelivery = controller;

    try {
      appendBotSegment(data, segments[0], attachmentPlan[0], {
        isFirst: true,
        isLast: false,
        visualResultType,
        visualResultLabel,
      });
      nextIndex = 1;

      while (!flushed && nextIndex < segments.length) {
        showTyping();
        const delayMs = computeSegmentDelayMs(segments[nextIndex]);
        await new Promise((resolve) => {
          resolveStep = resolve;
          pacingTimerId = window.setTimeout(() => {
            pacingTimerId = null;
            resolveStep = null;
            resolve();
          }, delayMs);
        });
        if (flushed) break;
        hideTyping();
        appendBotSegment(data, segments[nextIndex], attachmentPlan[nextIndex], {
          isFirst: false,
          isLast: nextIndex === segments.length - 1,
          visualResultType,
          visualResultLabel,
        });
        nextIndex++;
      }
    } finally {
      if (activeBotDelivery === controller) activeBotDelivery = null;
      hideTyping();
    }
  }

  /* ============================================================
     SEND MESSAGE (TEXT) TO API
     ============================================================ */

  async function executeChatRequest(payload, displayText, burstItems = null) {
    if (!displayText || sessionExpired || widgetRoot()?.sessionExpired || widgetRoot()?.contactSubmitting) return;

    const hasBurstItems = Array.isArray(burstItems) && burstItems.length > 0;
    let optimisticIndices = hasBurstItems
      ? burstItems.map((item) => item.optimisticIndex).filter((idx) => Number.isInteger(idx))
      : [];
    let requestSent = false;

    try {
      await ensureSessionReady();
      if (!hasBurstItems) {
        const idx = appendUserMessage(displayText);
        if (Number.isInteger(idx)) optimisticIndices = [idx];
      }
      showTyping();

      requestSent = true;
      const response = await fetch(`${apiBaseUrl}/api/v1/chat`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "X-Rentzy-Session-Token": SESSION_TOKEN
        },
        body: JSON.stringify({
          session_id: SESSION_ID,
          ...payload
        })
      });
      const data = await readApiResponse(response);
      if (data && data.session_id && data.session_id !== SESSION_ID) {
        SESSION_ID = data.session_id;
        localStorage.setItem(STORAGE_KEY_SESSION, SESSION_ID);
      }
      await deliverBotResponsePaced(data);
      if (!hasBurstItems && payload.message) clearSubmittedDraft(payload.message);
      if (data.identity_updated && widgetRoot()) widgetRoot().contactFormVisible = false;
      else if (data.offer_contact || data.require_contact_info) showContactForm();
    } catch (error) {
      removeRejectedMessages(optimisticIndices, error);
      if (error?.httpStatus !== 401 && hasBurstItems) {
        const input = document.getElementById("rw-input");
        if (input && !input.value.trim()) {
          input.value = burstItems.map((item) => item.text).join("\n");
          autoResize(input);
        }
      }
      appendServiceError(sessionFailureMessage(error, requestSent
        ? "Chưa xác nhận được kết quả gửi tin. Nội dung vẫn được giữ; bạn kiểm tra hội thoại trước khi gửi lại nhé."
        : "Chưa kết nối được với phiên chat. Nội dung vẫn được giữ; bạn thử lại sau nhé."));
    } finally {
      hideTyping();
      const currentRoot = widgetRoot();
      if (currentRoot) currentRoot.resetting = false;
    }
  }

  function sendChatRequest(payload, displayText) {
    if (!displayText || sessionExpired || widgetRoot()?.sessionExpired || widgetRoot()?.contactSubmitting) return Promise.resolve();
    flushActiveBotDelivery();
    return enqueueQueueJob(() => executeChatRequest(payload, displayText, null));
  }

  function sendMessage(text) {
    if (!text) return Promise.resolve();
    return sendChatRequest({ message: text }, text);
  }

  function showContactForm() {
    const root = widgetRoot();
    if (!root || !SESSION_ID || sessionExpired || root.sessionExpired) return;
    root.contactFormVisible = true;
    root.updateComplete.then(scrollToBottom);
  }

  function dismissContactForm() {
    const root = widgetRoot();
    if (!root || sessionExpired || root.sessionExpired) return;
    root.contactFormVisible = false;
  }

  async function submitContactForm(form) {
    const root = widgetRoot();
    if (!root || root.contactSubmitting || sessionExpired || root.sessionExpired || isSending || queueRunning) return;
    const fields = new FormData(form);
    const rawPhone = String(fields.get("phone") || "");
    const digits = rawPhone.replace(/\D/g, "");
    const phone = digits.startsWith("84") && digits.length === 11 ? `0${digits.slice(2)}` : digits;
    if (!/^0\d{9}$/.test(phone)) {
      root.contactError = "Số điện thoại cần có 10 số và bắt đầu bằng 0.";
      return;
    }
    root.contactSubmitting = true;
    root.contactError = "";
    try {
      await ensureSessionReady();
      const response = await fetch(`${apiBaseUrl}/api/v1/chat/contact`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Rentzy-Session-Token": SESSION_TOKEN },
        body: JSON.stringify({ session_id: SESSION_ID, phone,
          name: String(fields.get("name") || ""), email: String(fields.get("email") || "") })
      });
      if (!response.ok) {
        const payload = await response.json().catch(() => null);
        const detail = typeof payload?.detail === "string" ? payload.detail : null;
        const messages = {
          401: "Phiên chat đã hết hạn. Bạn tải lại trang và yêu cầu tư vấn lần nữa nhé.",
          409: "Phiên tư vấn đã thay đổi. Bạn nhắn lại yêu cầu tư vấn rồi gửi form nhé.",
          422: "Thông tin liên hệ chưa hợp lệ. Bạn kiểm tra số điện thoại, tên và email nhé.",
          503: "Dịch vụ ghi nhận tư vấn đang tạm thời không sẵn sàng. Bạn thử lại sau nhé."
        };
        const error = new Error(`HTTP ${response.status}`);
        error.httpStatus = response.status;
        error.code = payload?.code;
        error.userMessage = ([409, 503].includes(response.status) && detail)
          || messages[response.status]
          || (response.status >= 500 ? "Máy chủ chưa thể ghi nhận thông tin lúc này. Bạn thử lại sau nhé." : null);
        throw error;
      }
      const result = await response.json();
      if (!result.accepted) throw new Error("Contact was not accepted");
      root.contactFormVisible = false;
      if (result.reply_message) appendBotResponse(result);
      if (result.reply_error) appendServiceError("Đã ghi nhận thông tin liên hệ, nhưng không tạo được câu trả lời.");
    } catch (error) {
      root.contactError = sessionFailureMessage(error, error?.userMessage || "Chưa xác nhận được kết quả ghi nhận. Thông tin vẫn được giữ; bạn kiểm tra trước khi gửi lại nhé.");
      console.warn("[RentzyWidget:ContactSubmitFailed]", error?.message || "network_error");
    } finally {
      root.contactSubmitting = false;
    }
  }

  function sendClientAction(actionName, displayText) {
    if (!actionName) return Promise.resolve();
    return sendChatRequest({ client_action: actionName }, displayText);
  }

  /* ============================================================
     SEND VISUAL SEARCH (MULTIPART IMAGE) TO API
     ============================================================ */

  async function executeVisualSearch(file, text, dataUrl, savedPreview) {
    const root = widgetRoot();
    let baselineMessageCount = null;
    let timeoutId = null;
    let previewObjectUrl = null;
    let keepPreviewObjectUrl = false;
    let optimisticIndex = null;
    let requestSent = false;

    try {
      await ensureSessionReady();

      // Show the selected image immediately while the visual search runs.
      const previewSrc = dataUrl || (previewObjectUrl = URL.createObjectURL(file));
      optimisticIndex = appendUserMessage(text || null, previewSrc);
      showVisualProgress();

      // Recover only the reply created by this request if its HTTP connection drops.
      const baselineHistory = await fetchChatHistorySnapshot();
      baselineMessageCount = Array.isArray(baselineHistory) ? baselineHistory.length : null;

      const formData = new FormData();
      formData.append("image", file);
      formData.append("session_id", SESSION_ID);
      if (text) formData.append("message", text);

      const controller = new AbortController();
      timeoutId = setTimeout(() => controller.abort(), VISUAL_SEARCH_TIMEOUT_MS);
      requestSent = true;
      const response = await fetch(`${apiBaseUrl}/api/v1/products/visual-search`, {
        method: "POST",
        headers: { "X-Rentzy-Session-Token": SESSION_TOKEN },
        body: formData,
        signal: controller.signal
      });
      clearTimeout(timeoutId);
      const data = await readApiResponse(response);
      if (data && data.session_id && data.session_id !== SESSION_ID) {
        SESSION_ID = data.session_id;
        localStorage.setItem(STORAGE_KEY_SESSION, SESSION_ID);
      }
      await deliverBotResponsePaced(data);
      clearSubmittedDraft(text, file);
      if (data.offer_contact || data.require_contact_info) showContactForm();
    } catch (err) {
      clearTimeout(timeoutId);
      console.warn("[RentzyWidget:VisualSearch] Primary response failed; checking session history.", err);

      removeRejectedMessage(optimisticIndex, err);
      // Never mistake another tab's reply for a request rejected as busy/expired.
      const canRecover = requestSent && !err?.code && (!err?.httpStatus || err.httpStatus === 504);
      const recoveredResponse = canRecover ? await recoverVisualSearchFromHistory(baselineMessageCount) : null;
      if (recoveredResponse) {
        await deliverBotResponsePaced(recoveredResponse);
        clearSubmittedDraft(text, file);
      } else {
        if (root && selectedImageFile === file) {
          let restoreUrl = savedPreview?.url || dataUrl || selectedImageDataUrl;
          if (!restoreUrl) {
            restoreUrl = previewObjectUrl || (previewObjectUrl = URL.createObjectURL(file));
            keepPreviewObjectUrl = true;
          }
          root.attachmentPreview = { url: restoreUrl, name: savedPreview?.name || file.name };
        }
        const isTimeout = err && (
          err.name === "AbortError" ||
          String(err).toLowerCase().includes("timeout") ||
          String(err).includes("504")
        );
        const errMsg = isTimeout
          ? "Chưa xác nhận được kết quả tìm ảnh sau khi chờ. Ảnh và nội dung vẫn được giữ; bạn kiểm tra trước khi gửi lại nhé."
          : "Chưa xác nhận được kết quả tìm ảnh. Ảnh và nội dung vẫn được giữ; bạn thử lại sau nhé.";
        appendServiceError(sessionFailureMessage(err, errMsg));
      }
    } finally {
      clearTimeout(timeoutId);
      if (previewObjectUrl && !keepPreviewObjectUrl) URL.revokeObjectURL(previewObjectUrl);
      hideVisualProgress();
    }
  }

  function sendVisualSearch(file, text, dataUrl) {
    if (!file || sessionExpired || widgetRoot()?.sessionExpired || widgetRoot()?.contactSubmitting) return Promise.resolve();
    flushActiveBotDelivery();

    const root = widgetRoot();
    const savedPreview = root?.attachmentPreview || (
      (dataUrl || selectedImageDataUrl)
        ? { url: dataUrl || selectedImageDataUrl, name: file.name }
        : null
    );
    if (root) root.attachmentPreview = null;

    return enqueueQueueJob(() => executeVisualSearch(file, text, dataUrl, savedPreview));
  }

  /* ============================================================
     INITIALIZATION
     ============================================================ */

  async function initialize() {
    await createLitWidgetDOM();
    loadChatHistoryIfNeeded().catch((error) => {
      console.warn("[RentzyWidget:SessionUnavailable]", error);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initialize, { once: true });
  } else {
    initialize();
  }
})();
