/**
 * Rentzy AI Advisor Chatbot Widget
 * v4.5 Persistent Quick Menu Edition
 *
 * Pure Vanilla JS
 * Zero Dependencies
 *
 * States:
 *   CLOSED
 *   OPEN (Conversational stream with persistent Quick Menu sub-bar)
 */

(function () {
  "use strict";

  /* ============================================================
     PREVENT DUPLICATE INITIALIZATION
     ============================================================ */

  if (window.RentzyWidgetInitialized) {
    return;
  }

  window.RentzyWidgetInitialized = true;

  const ASSISTANT_DISPLAY_NAME = "RenzieAI";

  /* ============================================================
     API ORIGIN
     ============================================================ */

  const scriptTag =
    document.currentScript ||
    document.querySelector('script[src*="rentzy-widget.js"]');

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
  const CHAT_HISTORY_REQUEST_TIMEOUT_MS = 8 * 1000;

  /* ============================================================
     CSS INJECTION (LINK + INLINE CRITICAL FALLBACK)
     ============================================================ */

  const cssHref = `${assetBaseUrl}/static/css/rentzy-widget.css?v=7.17`;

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
        --rw-window-w: 490px !important;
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
        .rw-launcher-btn,
        .rw-launcher-btn::before,
        .rw-launcher-btn .rw-mascot-eyes,
        .rw-launcher-btn .rw-mascot-hanger,
        .rw-launcher-btn .rw-mascot-dress,
        .rw-avatar--animated .rw-mascot-icon,
        .rw-avatar--animated .rw-mascot-eyes,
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

        /* Giữ khoảng cách an toàn với các cạnh viewport */
        top: 24px !important;
        right: 24px !important;
        bottom: 24px !important;

        width: min(490px, calc(100vw - 48px)) !important;

        /* Chiều cao tự co theo vùng hiển thị */
        height: auto !important;
        max-height: none !important;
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
      }

      @media (max-width: 768px) {
        .rw-chat-window {
          top: 16px !important;
          right: 16px !important;
          bottom: 16px !important;
          left: auto !important;

          width: min(490px, calc(100vw - 32px)) !important;
          height: auto !important;
          max-height: none !important;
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
      .rw-welcome-options {
        display: grid !important;
        grid-template-columns: repeat(2, 1fr) !important;
        gap: 6px !important;
        margin-top: 10px !important;
        padding-top: 10px !important;
        border-top: 1px dashed rgba(232, 228, 220, 0.9) !important;
      }
      .rw-welcome-chip {
        display: flex !important;
        align-items: center !important;
        justify-content: space-between !important;
        padding: 7px 9px !important;
        background: #ffffff !important;
        border: 1px solid rgba(238, 124, 85, 0.35) !important;
        border-radius: 9px !important;
        cursor: pointer !important;
        text-align: left !important;
        transition: all 0.18s ease !important;
        box-shadow: 0 1px 3px rgba(0, 0, 0, 0.03) !important;
        min-height: 34px !important;
        box-sizing: border-box !important;
        font-family: inherit !important;
      }
      .rw-welcome-chip:hover {
        background: #fff4ef !important;
        border-color: #bd5938 !important;
        transform: translateY(-1px) !important;
        box-shadow: 0 3px 8px rgba(239, 159, 132, 0.12) !important;
      }
      .rw-wchip-label {
        font-size: 11.5px !important;
        font-weight: 600 !important;
        color: #1a1817 !important;
        line-height: 1.25 !important;
      }
      .rw-welcome-chip:hover .rw-wchip-label {
        color: #934224 !important;
      }
      .rw-wchip-badge {
        font-size: 8px !important;
        font-weight: 700 !important;
        text-transform: uppercase !important;
        letter-spacing: 0.3px !important;
        padding: 1.5px 4.5px !important;
        border-radius: 4px !important;
        background: rgba(156, 149, 142, 0.15) !important;
        color: #7d756d !important;
        flex-shrink: 0 !important;
        margin-left: 4px !important;
        line-height: 1.1 !important;
      }
      .rw-welcome-chip:hover .rw-wchip-badge {
        background: rgba(239, 159, 132, 0.12) !important;
        color: #934224 !important;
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
        background: #bd5938 !important;
        color: #ffffff !important;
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
    `;
    document.head.appendChild(styleEl);
  }

  /* ============================================================
     SESSION & USER PROFILE (LOCALSTORAGE + REDIS TTL 24H)
     ============================================================ */

  const STORAGE_KEY_SESSION = "rentzy_askme_session_id";
  const STORAGE_KEY_SESSION_TOKEN = "rentzy_askme_session_token";
  const STORAGE_KEY_PROFILE = "rentzy_user_profile";
  const DEFAULT_INPUT_PLACEHOLDER = "Nhập câu hỏi hoặc tải ảnh tìm đồ...";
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
    const response = await fetch(`${apiBaseUrl}/api/v1/chat/session`, { method: "POST" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (!data.session_id || !data.session_token) throw new Error("Invalid session response");
    storeSessionCredentials(data);
    return true;
  }

  let historyLoaded = false;
  let historyLoadPromise = null;

  /* ============================================================
     STATE
     ============================================================ */

  let isOpen = false;
  let isSending = false;
  let quickMenuVisible = true;
  let tooltipTimer = null;
  let selectedImageFile = null;
  let selectedImageDataUrl = null;

  /* ============================================================
     QUICK ACTIONS MENU DATA
     ============================================================ */

  /* ============================================================
     QUICK ACTIONS MENU DATA (4 chủ đề cốt lõi nhất của Rentzy)
     ============================================================ */

  const PRIMARY_MENU = [
    {
      emoji: "👗",
      title: "Tìm bằng hình ảnh",
      query: "action:find_outfit"
    },
    {
      emoji: "💎",
      title: "Gói thành viên",
      query: "Các gói Membership thành viên tại Rentzy gồm những gì?"
    },
    {
      emoji: "📍",
      title: "Địa chỉ Showroom",
      query: "action:showroom_address"
    },
    {
      emoji: "📞",
      title: "Liên hệ tư vấn",
      query: "Tôi cần liên hệ tư vấn"
    }
  ];

  const MORE_MENU = [];
  const WELCOME_OCCASIONS = [];
  let isMoreExpanded = false;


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

  function now() {
    return new Date().toLocaleTimeString("vi-VN", {
      hour: "2-digit",
      minute: "2-digit"
    });
  }

  /* ============================================================
     MINIMAL MARKDOWN PARSER & ENTITY HIGHLIGHTER
     ============================================================ */

  function renderMarkdown(raw) {
    if (!raw) return "";

    let text = esc(raw);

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
    const htmlLines = lines.map((line) => {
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
    });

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

  /* ============================================================
     STARTER MENU HTML BUILDER (4 mục chính + mục "Xem thêm")
     ============================================================ */

  function renderChipButton(item) {
    return `
      <button
        type="button"
        class="rw-menu-chip rw-chip-is-active"
        data-query="${esc(item.query)}"
        data-title="${esc(item.title)}"
      >
        <div class="rw-chip-text-group">
          <div class="rw-chip-title-line">
            <span class="rw-chip-emoji">${item.emoji}</span>
            <span class="rw-chip-label">${esc(item.title)}</span>
          </div>
        </div>
        <svg class="rw-chip-arrow" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M8.59 16.59L13.17 12 8.59 7.41 10 6l6 6-6 6z"/>
        </svg>
      </button>
    `;
  }

  function buildStarterMenuHTML() {
    const primaryHtml = PRIMARY_MENU.map(renderChipButton).join("");
    return `
      <div class="rw-starter-primary-grid rw-starter-4grid">
        ${primaryHtml}
      </div>
    `;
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

  function buildWelcomeHTML() {
    const displayName = "";
    return `
      <div class="rw-welcome-area" id="rw-welcome-card" aria-label="Lời chào Rentzy">
        <div class="rw-msg rw-msg-bot">
          <div class="rw-bot-icon" aria-hidden="true">${buildMascotIconHTML(true)}</div>
          <div class="rw-msg-content">
            <div class="rw-msg-bubble">
              <div class="rw-welcome-text">
                Chào Nàng${displayName}! Nàng đã chọn được mẫu đầm ưng ý chưa ạ? Nàng chỉ cần gửi ảnh mẫu đầm Nàng thích để Rentzy tìm đồ và báo giá ngay nhé! Hoặc Nàng cũng có thể yêu cầu Chat với Sale bất cứ lúc nào ạ.
              </div>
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

  function createWidgetDOM() {
    if (document.getElementById("rentzy-widget-root")) {
      return;
    }

    const root = document.createElement("div");
    root.id = "rentzy-widget-root";

    root.innerHTML = `
      <!-- LAUNCHER TOOLTIP -->
      <div class="rw-launcher-tooltip" id="rw-tooltip" role="status" title="Nhấn để trò chuyện cùng ${ASSISTANT_DISPLAY_NAME}">
        <div class="rw-tooltip-shimmer" aria-hidden="true"></div>
        <div class="rw-tooltip-body" id="rw-tooltip-body">
          <span class="rw-tooltip-emoji" aria-hidden="true">😍</span>
          <span class="rw-tooltip-text">Chọn đồ cùng mình nhé.</span>
        </div>
        <button class="rw-tooltip-close" id="rw-tooltip-close" type="button" aria-label="Đóng thông báo">&times;</button>
      </div>

      <!-- LAUNCHER FAB -->
      <button class="rw-launcher-btn" id="rw-launcher" type="button" aria-label="Mở ${ASSISTANT_DISPLAY_NAME}" aria-expanded="false">
        ${buildMascotIconHTML()}
      </button>

      <!-- CHAT WINDOW -->
      <section
        class="rw-chat-window"
        id="rw-window"
        role="dialog"
        aria-modal="false"
        aria-label="${ASSISTANT_DISPLAY_NAME}"
        aria-hidden="true"
      >
        <!-- HEADER -->
        <header class="rw-header">
          <div class="rw-header-profile">
            <div class="rw-avatar-wrapper">
              <div class="rw-avatar rw-avatar--animated" aria-hidden="true">${buildMascotIconHTML(true)}</div>
              <span class="rw-online-dot" title="Đang trực tuyến" aria-label="Đang trực tuyến"></span>
            </div>
            <div class="rw-header-title">
              <h4>${ASSISTANT_DISPLAY_NAME}</h4>
              <p>Trực tuyến</p>
            </div>
          </div>
          <div class="rw-header-actions">
            <button id="rw-btn-reset" type="button" title="Đổi thông tin &amp; Bắt đầu phiên mới" aria-label="Đổi thông tin và bắt đầu phiên mới">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M17.65 6.35C16.2 4.9 14.21 4 12 4c-4.42 0-7.99 3.58-7.99 8s3.57 8 7.99 8c3.73 0 6.84-2.55 7.73-6h-2.08c-.82 2.33-3.04 4-5.65 4-3.31 0-6-2.69-6-6s2.69-6 6-6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/>
              </svg>
            </button>
            <button id="rw-btn-close" type="button" title="Đóng chat" aria-label="Đóng cửa sổ tư vấn">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/>
              </svg>
            </button>
          </div>
        </header>

        <!-- PERSISTENT QUICK MENU SUB-BAR & ACCORDION -->
        <div class="rw-quick-menu-wrapper" id="rw-quick-menu-wrapper">
          <button
            type="button"
            class="rw-quick-menu-toggle"
            id="rw-quick-menu-toggle"
            title="Ẩn chủ đề nhanh"
            aria-expanded="true"
          >
            <span class="rw-toggle-left">
              <span class="rw-toggle-icon">💬</span>
              <span class="rw-toggle-text">Chủ đề nhanh</span>
            </span>
            <svg class="rw-toggle-chevron" id="rw-toggle-chevron" viewBox="0 0 24 24" aria-hidden="true">
              <path d="M7.41 8.59L12 13.17l4.59-4.58L18 10l-6 6-6-6 1.41-1.41z"/>
            </svg>
          </button>
          <div class="rw-quick-menu-body" id="rw-quick-menu-body">
            <div class="rw-starter-menu" id="rw-starter-menu">
              ${buildStarterMenuHTML()}
            </div>
          </div>
        </div>

        <!-- CONVERSATION STREAM BODY -->
        <main
          class="rw-messages-body"
          id="rw-messages"
          aria-live="polite"
          aria-relevant="additions"
        >
          ${buildWelcomeHTML()}
        </main>

        <!-- FOOTER INPUT CONTAINER -->
        <div class="rw-footer-container">
          <!-- ATTACHMENT PREVIEW -->
          <div class="rw-attachment-preview" id="rw-attachment-preview" style="display: none;">
            <div class="rw-attachment-thumb-box">
              <img id="rw-attachment-thumb" src="" alt="Ảnh trang phục đính kèm" />
            </div>
            <div class="rw-attachment-meta">
              <span class="rw-attachment-name" id="rw-attachment-name"></span>
              <span class="rw-attachment-tag">Tìm đồ bằng hình ảnh AI</span>
            </div>
            <button class="rw-attachment-remove-btn" id="rw-attachment-remove" type="button" aria-label="Xóa ảnh">&times;</button>
          </div>

          <div class="rw-footer">
            <input type="file" id="rw-file-input" accept="image/png,image/jpeg,image/webp,image/jpg" style="display: none;" />
            <button class="rw-attach-btn" id="rw-attach-btn" type="button" aria-label="Đính kèm ảnh trang phục" title="Tìm đồ bằng hình ảnh">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"></path>
                <circle cx="12" cy="13" r="4"></circle>
              </svg>
            </button>
            <textarea
              class="rw-input-box"
              id="rw-input"
              placeholder="Nhập câu hỏi hoặc tải ảnh tìm đồ..."
              rows="1"
              autocomplete="off"
              aria-label="Nhập câu hỏi cho ${ASSISTANT_DISPLAY_NAME}"
            ></textarea>
            <button class="rw-send-btn" id="rw-send" type="button" aria-label="Gửi tin nhắn">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M2.01 21L23 12 2.01 3 2 10l15 2-15 2z"/>
              </svg>
            </button>
          </div>
        </div>

        <div class="rw-footer-brand">
          Powered by <a href="https://rentzy.vn" target="_blank" rel="noopener noreferrer">Rentzy</a> · Fashion AI
        </div>
      </section>
    `;

    document.body.appendChild(root);

    setupEventListeners();

    // Show tooltip after 1.2s delay if not previously dismissed
    const isDismissed = sessionStorage.getItem("rentzy_tooltip_dismissed") === "true";
    if (!isDismissed) {
      setTimeout(() => {
        const tooltipEl = document.getElementById("rw-tooltip");
        if (tooltipEl && !isOpen) {
          tooltipEl.classList.add("rw-show");
        }
      }, 1200);

      // Auto-hide after 35 seconds of inactivity
      tooltipTimer = window.setTimeout(hideTooltip, 35000);
    }
  }

  /* Chat history rendering is retained for future explicit restore flows. */
  function renderChatHistoryMessages(historyList) {
    const container = document.getElementById("rw-messages");
    if (!container || !Array.isArray(historyList) || historyList.length === 0) return;

    container.innerHTML = "";

    historyList.forEach((msg) => {
      if (msg.role === "user") {
        let displayText = msg.content || "";
        const isPlaceholder = !displayText || displayText === "[Đã gửi một hình ảnh trang phục]" || displayText === "Tìm trang phục tương tự mẫu này";
        if (isPlaceholder) {
          displayText = "Người dùng đã gửi 1 ảnh";
        }
        appendUserMessage(displayText);
      } else if (msg.role === "assistant") {
        appendBotResponse({
          reply_message: msg.content,
          suggested_options: msg.suggested_options || [],
          products: msg.products || []
        });
      }
    });

    scrollToBottom();
  }

  function loadChatHistoryIfNeeded() {
    if (historyLoaded) return Promise.resolve(true);
    if (historyLoadPromise) return historyLoadPromise;

    if (!SESSION_ID || !SESSION_TOKEN) {
      return createSecureSession().then(() => loadChatHistoryIfNeeded());
    }
    const sessionAtStart = SESSION_ID;
    const input = document.getElementById("rw-input");
    if (input) {
      input.disabled = true;
      input.placeholder = "Đang khôi phục cuộc trò chuyện...";
    }

    historyLoadPromise = fetch(`${apiBaseUrl}/api/v1/chat/history/${sessionAtStart}`, {
      headers: { "X-Rentzy-Session-Token": SESSION_TOKEN },
      cache: "no-store"
    })
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
      })
      .then((data) => {
        if (SESSION_ID !== sessionAtStart) return true;
        if (data.chat_history && Array.isArray(data.chat_history) && data.chat_history.length > 0) {
          renderChatHistoryMessages(data.chat_history);
        }
        historyLoaded = true;
        return true;
      })
      .catch(async (error) => {
        console.warn("[RentzyWidget:HistoryRestoreFailed] Starting a fresh session.", error);
        if (SESSION_ID === sessionAtStart) {
          SESSION_ID = null;
          SESSION_TOKEN = null;
          localStorage.removeItem(STORAGE_KEY_SESSION);
          localStorage.removeItem(STORAGE_KEY_SESSION_TOKEN);
          await createSecureSession();
          historyLoaded = true;
          const messages = document.getElementById("rw-messages");
          if (messages) messages.innerHTML = buildWelcomeHTML();
        }
        return true;
      })
      .finally(() => {
        historyLoadPromise = null;
        const currentInput = document.getElementById("rw-input");
        if (currentInput) {
          currentInput.disabled = false;
          currentInput.placeholder = DEFAULT_INPUT_PLACEHOLDER;
        }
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

  function setupEventListeners() {
    const launcher = document.getElementById("rw-launcher");
    const closeBtn = document.getElementById("rw-btn-close");
    const resetBtn = document.getElementById("rw-btn-reset");
    const sendBtn = document.getElementById("rw-send");
    const input = document.getElementById("rw-input");
    const attachBtn = document.getElementById("rw-attach-btn");
    const fileInput = document.getElementById("rw-file-input");
    const removeAttachBtn = document.getElementById("rw-attachment-remove");
    const tooltip = document.getElementById("rw-tooltip");
    const tooltipClose = document.getElementById("rw-tooltip-close");
    const quickToggleBtn = document.getElementById("rw-quick-menu-toggle");
    const starterMenu = document.getElementById("rw-starter-menu");

    if (launcher) launcher.addEventListener("click", toggleChat);
    if (closeBtn) closeBtn.addEventListener("click", closeChat);
    if (resetBtn) resetBtn.addEventListener("click", resetChat);
    if (sendBtn) sendBtn.addEventListener("click", handleSend);

    if (attachBtn && fileInput) {
      attachBtn.addEventListener("click", () => fileInput.click());
      fileInput.addEventListener("change", handleFileSelected);
    }

    if (removeAttachBtn) {
      removeAttachBtn.addEventListener("click", clearSelectedImage);
    }

    if (input) {
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
          event.preventDefault();
          handleSend();
        }
      });
      input.addEventListener("input", () => autoResize(input));

      // Cho phép paste ảnh trực tiếp từ clipboard vào ô chat hoặc bất kỳ đâu trong khung chat
      function handleClipboardPaste(event) {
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

    if (quickToggleBtn) {
      quickToggleBtn.addEventListener("click", toggleQuickMenu);
    }

    if (starterMenu) {
      starterMenu.addEventListener("click", handleStarterClick);
    }

    const messages = document.getElementById("rw-messages");
    if (messages) {
      messages.addEventListener("click", handleMessagesClick);
    }

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && isOpen) {
        closeChat();
      }
    });
  }

  /* ============================================================
     PERSISTENT QUICK MENU TOGGLE LOGIC
     ============================================================ */

  function toggleQuickMenu() {
    quickMenuVisible = !quickMenuVisible;
    updateQuickMenuUI();
  }

  function updateQuickMenuUI() {
    const wrapper = document.getElementById("rw-quick-menu-wrapper");
    const toggleBtn = document.getElementById("rw-quick-menu-toggle");
    if (!wrapper || !toggleBtn) return;

    if (quickMenuVisible) {
      wrapper.classList.remove("rw-menu-collapsed");
      toggleBtn.setAttribute("title", "Ẩn chủ đề nhanh");
      toggleBtn.setAttribute("aria-expanded", "true");
    } else {
      wrapper.classList.add("rw-menu-collapsed");
      toggleBtn.setAttribute("title", "Hiện chủ đề nhanh");
      toggleBtn.setAttribute("aria-expanded", "false");
    }
  }

  function updateStarterMenuUI() {
    const starterMenu = document.getElementById("rw-starter-menu");
    if (starterMenu) {
      starterMenu.innerHTML = buildStarterMenuHTML();
    }
  }

  function handleStarterClick(event) {
    const moreToggleBtn = event.target.closest("#rw-btn-more-toggle");
    if (moreToggleBtn) {
      event.preventDefault();
      event.stopPropagation();
      isMoreExpanded = !isMoreExpanded;
      updateStarterMenuUI();
      return;
    }

    const button = event.target.closest(".rw-menu-chip");
    if (!button || isSending) return;

    const query = button.dataset.query;
    if (query === "action:open_file_picker") {
      const fileInput = document.getElementById("rw-file-input");
      if (fileInput) fileInput.click();
      return;
    }
    if (query === "action:find_outfit") {
      handleFindOutfitAction();
      return;
    }
    if (query === "action:showroom_address") {
      sendClientAction("get_showroom_address", "Tôi muốn xem địa chỉ showroom Rentzy");
      return;
    }
    if (query) {
      sendMessage(query);
    }
  }

  function handleFindOutfitAction() {
    sendClientAction(
      "show_visual_search_guidance",
      "Tôi muốn tìm sản phẩm bằng hình ảnh"
    );
  }

  async function sendClientAction(actionName, displayText) {
    if (!actionName || isSending) return;

    isSending = true;
    const sendBtn = document.getElementById("rw-send");
    if (sendBtn) sendBtn.disabled = true;

    try {
      await ensureSessionReady();
      appendUserMessage(displayText || actionName);
      showTyping();

      const response = await fetch(`${apiBaseUrl}/api/v1/chat`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "X-Rentzy-Session-Token": SESSION_TOKEN
        },
        body: JSON.stringify({
          session_id: SESSION_ID,
          client_action: actionName
        })
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      appendBotResponse(data);
    } catch (_) {
      appendBotResponse({
        reply_message: "Dạ hiện tại hệ thống chưa thể thực hiện thao tác này. Nàng vui lòng thử lại sau nhé ạ."
      });
    } finally {
      isSending = false;
      if (sendBtn) sendBtn.disabled = false;
      const input = document.getElementById("rw-input");
      if (input) input.focus();
    }
  }

  function handleMessagesClick(event) {
    const uploadHero = event.target.closest("#rw-welcome-upload-hero");
    if (uploadHero) {
      const fileInput = document.getElementById("rw-file-input");
      if (fileInput) fileInput.click();
      return;
    }

    const welcomeChip = event.target.closest(".rw-welcome-chip");
    if (welcomeChip && !isSending) {
      const query = welcomeChip.dataset.query;
      if (query) {
        sendMessage(query);
      }
      return;
    }

    const pillBtn = event.target.closest(".rw-pill-btn");
    if (pillBtn && !isSending) {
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
    if (!file.type || !file.type.startsWith("image/")) {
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
      selectedImageDataUrl = e.target.result;
      const previewEl = document.getElementById("rw-attachment-preview");
      const thumbEl = document.getElementById("rw-attachment-thumb");
      const nameEl = document.getElementById("rw-attachment-name");
      if (previewEl && thumbEl && nameEl) {
        thumbEl.src = selectedImageDataUrl;
        nameEl.textContent = file.name;
        previewEl.style.display = "flex";
      }
      const input = document.getElementById("rw-input");
      if (input) input.focus();
    };
    reader.readAsDataURL(file);
  }

  function clearSelectedImage() {
    selectedImageFile = null;
    selectedImageDataUrl = null;
    const fileInput = document.getElementById("rw-file-input");
    if (fileInput) fileInput.value = "";
    const previewEl = document.getElementById("rw-attachment-preview");
    if (previewEl) previewEl.style.display = "none";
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

  function handleSend() {
    const input = document.getElementById("rw-input");
    const text = input ? input.value.trim() : "";

    if ((!text && !selectedImageFile) || isSending) return;

    if (input) {
      input.value = "";
      input.style.height = "36px";
    }

    if (selectedImageFile) {
      const fileToSend = selectedImageFile;
      const dataUrlToSend = selectedImageDataUrl;
      clearSelectedImage();
      sendVisualSearch(fileToSend, text, dataUrlToSend);
    } else {
      sendMessage(text);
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

    const root = document.getElementById("rentzy-widget-root");
    const windowEl = document.getElementById("rw-window");
    const launcher = document.getElementById("rw-launcher");

    root.classList.add("rw-is-open");
    windowEl.classList.add("rw-open");
    windowEl.setAttribute("aria-hidden", "false");
    launcher.setAttribute("aria-expanded", "true");

    hideTooltip();
    window.setTimeout(() => {
      const input = document.getElementById("rw-input");
      if (input) input.focus();
    }, 180);
  }

  function closeChat() {
    isOpen = false;

    const root = document.getElementById("rentzy-widget-root");
    const windowEl = document.getElementById("rw-window");
    const launcher = document.getElementById("rw-launcher");

    root.classList.remove("rw-is-open");
    windowEl.classList.remove("rw-open");
    windowEl.setAttribute("aria-hidden", "true");
    launcher.setAttribute("aria-expanded", "false");

    launcher.focus();
  }

  /* ============================================================
     RESET CHAT HISTORY
     ============================================================ */

  async function resetChat() {
    if (isSending) return;

    isSending = true;
    const resetBtn = document.getElementById("rw-btn-reset");
    if (resetBtn) resetBtn.disabled = true;

    try {
      await ensureSessionReady();
      const oldSessionId = SESSION_ID;
      const response = await fetch(`${apiBaseUrl}/api/v1/chat/reset`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "X-Rentzy-Session-Token": SESSION_TOKEN
        },
        body: JSON.stringify({ session_id: oldSessionId })
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);

      clearSelectedImage();
      isMoreExpanded = false;
      quickMenuVisible = true;
      updateQuickMenuUI();
      updateStarterMenuUI();

      const resetData = await response.json();
      storeSessionCredentials(resetData);
      historyLoaded = true;
      historyLoadPromise = null;

      const messages = document.getElementById("rw-messages");
      if (messages) messages.innerHTML = buildWelcomeHTML();

      const input = document.getElementById("rw-input");
      if (input) {
        input.value = "";
        input.style.height = "36px";
        input.focus();
      }
    } catch (error) {
      console.warn("[RentzyWidget:ResetFailed]", error);
      appendBotResponse({
        reply_message: "Rentzy chưa thể làm mới cuộc trò chuyện lúc này. Lịch sử hiện tại vẫn được giữ nguyên, Nàng vui lòng thử lại nhé!"
      });
    } finally {
      isSending = false;
      if (resetBtn) resetBtn.disabled = false;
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

  function appendUserMessage(text, imageSrc) {
    const container = document.getElementById("rw-messages");
    if (!container) return;

    const element = document.createElement("div");
    element.className = "rw-msg rw-msg-user";

    const imgPreviewHtml = imageSrc
      ? `<div class="rw-user-img-preview"><img src="${esc(imageSrc)}" alt="Ảnh trang phục đã gửi" /></div>`
      : "";
    const textHtml = text ? `<div>${esc(text)}</div>` : "";

    element.innerHTML = `
      <div class="rw-msg-content">
        <div class="rw-msg-bubble">
          ${imgPreviewHtml}
          ${textHtml}
        </div>
        <span class="rw-msg-time">${now()}</span>
      </div>
    `;

    container.appendChild(element);
    scrollToBottom();
  }

  /* ============================================================
     TYPING INDICATOR
     ============================================================ */

  function showTyping() {
    const container = document.getElementById("rw-messages");
    if (!container) return;

    hideTyping();

    const element = document.createElement("div");
    element.id = "rw-typing";
    element.className = "rw-typing-wrap";
    element.innerHTML = `
      <div class="rw-bot-icon" aria-hidden="true">${buildMascotIconHTML(true)}</div>
      <div class="rw-typing" aria-label="${ASSISTANT_DISPLAY_NAME} đang trả lời">
        <div class="rw-typing-dot"></div>
        <div class="rw-typing-dot"></div>
        <div class="rw-typing-dot"></div>
      </div>
    `;

    container.appendChild(element);
    scrollToBottom();
  }

  function hideTyping() {
    const element = document.getElementById("rw-typing");
    if (element) {
      element.remove();
    }
  }

  let visualProgressTimer = null;

  function showVisualProgress() {
    const container = document.getElementById("rw-messages");
    if (!container) return;

    hideVisualProgress();
    hideTyping();

    const element = document.createElement("div");
    element.id = "rw-visual-progress";
    element.className = "rw-typing-wrap rw-visual-progress-wrap";
    element.innerHTML = `
      <div class="rw-bot-icon" aria-hidden="true">${buildMascotIconHTML(true)}</div>
      <div class="rw-visual-progress-bubble">
        <div class="rw-progress-spinner"></div>
        <div class="rw-progress-text-wrap">
          <span id="rw-progress-status" class="rw-progress-status-text">Đang tìm kiếm thông tin mẫu trang phục...</span>
          <span class="rw-progress-subtext">Nàng đợi Rentzy một chút nhé</span>
        </div>
      </div>
    `;

    container.appendChild(element);
    scrollToBottom();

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
      const statusEl = document.getElementById("rw-progress-status");
      while (currentStep < steps.length && elapsed >= steps[currentStep].at) {
        if (statusEl) {
          statusEl.textContent = steps[currentStep].text;
          statusEl.classList.add("rw-fade-in");
          setTimeout(() => statusEl.classList.remove("rw-fade-in"), 500);
        }
        currentStep++;
      }
    }, 1000);
  }

  function hideVisualProgress() {
    if (visualProgressTimer) {
      clearInterval(visualProgressTimer);
      visualProgressTimer = null;
    }
    const element = document.getElementById("rw-visual-progress");
    if (element) {
      element.remove();
    }
  }

  /* ============================================================
     APPEND BOT RESPONSE (WITH PRODUCT CARDS SUPPORT)
     ============================================================ */

  function appendBotResponse(data) {
    hideVisualProgress();
    hideTyping();

    const container = document.getElementById("rw-messages");
    if (!container) return;

    const element = document.createElement("div");
    element.className = "rw-msg rw-msg-bot";

    const visualResultLabels = {
      exact_match: "Đã tìm thấy đúng sản phẩm Rentzy",
      similar_match: "Sản phẩm tương tự tại Rentzy",
      no_confident_match: "Chưa tìm thấy kết quả đủ tin cậy",
    };
    const visualResultType = Object.prototype.hasOwnProperty.call(
      visualResultLabels,
      data.visual_result_type
    ) ? data.visual_result_type : null;
    const visualResultLabel = visualResultType
      ? visualResultLabels[visualResultType]
      : "";
    let replyMessage = data.reply_message || "";
    const markdownHeading = visualResultLabel ? `**${visualResultLabel}**` : "";
    if (markdownHeading && replyMessage.trimStart().startsWith(markdownHeading)) {
      const headingOffset = replyMessage.indexOf(markdownHeading);
      replyMessage = replyMessage
        .slice(0, headingOffset)
        .concat(replyMessage.slice(headingOffset + markdownHeading.length))
        .trimStart();
    }
    const text = renderMarkdown(replyMessage);
    const visualResultHtml = visualResultType
      ? `<div class="rw-visual-result rw-visual-result-${esc(visualResultType)}">${esc(visualResultLabel)}</div>`
      : "";

    let productsHtml = "";
    if (
      visualResultType !== "no_confident_match" &&
      data.products &&
      Array.isArray(data.products) &&
      data.products.length > 0
    ) {
      productsHtml = `
        <div class="rw-product-cards-carousel">
          ${data.products
          .map((p) => {
            const priceFormatted = (p.rental_price || 0).toLocaleString("vi-VN") + "đ";
            const sizes = p.available_sizes && p.available_sizes.length > 0 ? p.available_sizes.join(", ") : "Freesize";
            const scorePercent = p.similarity_score ? Math.round(p.similarity_score * 100) : null;
            const matchScore = p.match_type === "exact"
              ? (scorePercent !== null ? `${scorePercent}% khớp mẫu` : "Đúng mẫu")
              : (scorePercent !== null ? `${scorePercent}% tương đồng` : "Mẫu tương tự");
            const detailUrl = p.product_detail_url || "https://rentzy.vn";
            const imgUrl = p.primary_image_url || "";
            return `
                <div class="rw-product-card">
                  <div class="rw-product-img-wrap">
                    <img src="${esc(imgUrl)}" alt="${esc(p.name)}" class="rw-product-img" loading="lazy" />
                    <span class="rw-product-match-badge">${esc(matchScore)}</span>
                  </div>
                  <div class="rw-product-details">
                    <h4 class="rw-product-title" title="${esc(p.name)}">${esc(p.name)}</h4>
                    <div class="rw-product-meta">
                      <span class="rw-product-price">${priceFormatted}<small>/3N</small></span>
                      <span class="rw-product-size">Size: ${esc(sizes)}</span>
                    </div>
                    ${p.rerank_reason ? `<div class="rw-product-reason" title="${esc(p.rerank_reason)}">${esc(p.rerank_reason)}</div>` : ""}
                    <a href="${esc(detailUrl)}" target="_blank" rel="noopener noreferrer" class="rw-product-link-btn">
                      Xem chi tiết ↗
                    </a>
                  </div>
                </div>
              `;
          })
          .join("")}
        </div>
      `;
    }

    let recommendationProductsHtml = "";
    if (
      data.recommendation_products &&
      Array.isArray(data.recommendation_products) &&
      data.recommendation_products.length > 0
    ) {
      recommendationProductsHtml = `
        <div class="rw-product-cards-carousel rw-recommendation-cards" aria-label="Sản phẩm tham khảo tại Rentzy">
          ${data.recommendation_products
          .map((p) => {
            const priceFormatted = p.rental_price
              ? `${Number(p.rental_price).toLocaleString("vi-VN")}đ`
              : "Xem giá";
            const sizes = p.available_sizes && p.available_sizes.length > 0
              ? p.available_sizes.join(", ")
              : "Freesize";
            const detailUrl = p.product_detail_url || "https://rentzy.vn";
            const imgUrl = p.primary_image_url || "";
            return `
                <div class="rw-product-card rw-recommendation-card">
                  <div class="rw-product-img-wrap">
                    <img src="${esc(imgUrl)}" alt="${esc(p.name)}" class="rw-product-img" loading="lazy" />
                    <span class="rw-product-match-badge rw-recommendation-badge">Gợi ý tham khảo</span>
                  </div>
                  <div class="rw-product-details">
                    <h4 class="rw-product-title" title="${esc(p.name)}">${esc(p.name)}</h4>
                    <div class="rw-product-meta">
                      <span class="rw-product-price">${priceFormatted}<small>${p.rental_price ? "/3N" : ""}</small></span>
                      <span class="rw-product-size">Size: ${esc(sizes)}</span>
                    </div>
                    <div class="rw-product-reason">${esc(p.recommendation_reason || "Thiết kế khác tại Rentzy")}</div>
                    <a href="${esc(detailUrl)}" target="_blank" rel="noopener noreferrer" class="rw-product-link-btn">
                      Xem chi tiết ↗
                    </a>
                  </div>
                </div>
              `;
          })
          .join("")}
        </div>
      `;
    }

    let inner = `
      <div class="rw-bot-icon" aria-hidden="true">${buildMascotIconHTML(true)}</div>
      <div class="rw-msg-content">
        <div class="rw-msg-bubble">
          ${visualResultHtml}
          <div class="rw-message-text">${text}</div>
          ${productsHtml}
          ${recommendationProductsHtml}
    `;

    if (
      Array.isArray(data.suggested_options) &&
      data.suggested_options.length > 0
    ) {
      inner += `
        <div class="rw-quick-replies">
          ${data.suggested_options
          .map((option) => {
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
          })
          .join("")}
        </div>
      `;
    }

    if (Array.isArray(data.actions) && data.actions.length > 0) {
      const allowedActions = data.actions.filter((action) => action && ["upload_image", "call_support", "open_map", "open_zalo"].includes(action.type));
      if (allowedActions.length > 0) {
        inner += `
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
    }

    inner += `
        </div>
        <span class="rw-msg-time">${now()}</span>
      </div>
    `;

    element.innerHTML = inner;

    element.querySelectorAll(".rw-pill-btn").forEach((button) => {
      button.addEventListener("click", () => {
        if (button.dataset.action === "upload_image") {
          const fileInput = document.getElementById("rw-file-input");
          if (fileInput && !isSending) fileInput.click();
        } else if (!isSending) {
          sendMessage(button.dataset.opt || button.dataset.raw);
        }
      });
    });

    container.appendChild(element);
    scrollToBottom();

  }

  /* ============================================================
     SEND MESSAGE (TEXT) TO API
     ============================================================ */

  async function sendMessage(text) {
    if (!text || isSending) return;

    isSending = true;

    const sendBtn = document.getElementById("rw-send");
    if (sendBtn) sendBtn.disabled = true;

    try {
      await ensureSessionReady();
      appendUserMessage(text);
      showTyping();

      const response = await fetch(`${apiBaseUrl}/api/v1/chat`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "X-Rentzy-Session-Token": SESSION_TOKEN
        },
        body: JSON.stringify({
          session_id: SESSION_ID,
          message: text
        })
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      if (data && data.session_id && data.session_id !== SESSION_ID) {
        SESSION_ID = data.session_id;
        localStorage.setItem(STORAGE_KEY_SESSION, SESSION_ID);
      }
      appendBotResponse(data);
    } catch (_) {
      appendBotResponse({
        reply_message:
          "Dạ hiện tại kết nối máy chủ đang bận. Nàng vui lòng thử lại sau nhé ạ."
      });
    } finally {
      isSending = false;
      if (sendBtn) sendBtn.disabled = false;
    }
  }

  /* ============================================================
     SEND VISUAL SEARCH (MULTIPART IMAGE) TO API
     ============================================================ */

  async function sendVisualSearch(file, text, dataUrl) {
    if (!file || isSending) return;

    isSending = true;

    const sendBtn = document.getElementById("rw-send");
    if (sendBtn) sendBtn.disabled = true;

    await ensureSessionReady();

    // Trong phiên hiện tại: Hiển thị ngay ảnh thumbnail xem trước cho người dùng
    const previewSrc = dataUrl || (file ? URL.createObjectURL(file) : null);
    appendUserMessage(text || null, previewSrc);
    showVisualProgress();

    // Capture the session boundary before starting the long request. If the
    // HTTP response is disconnected while the backend continues processing,
    // this lets the widget recover only the newly persisted assistant reply.
    const baselineHistory = await fetchChatHistorySnapshot();
    const baselineMessageCount = Array.isArray(baselineHistory)
      ? baselineHistory.length
      : null;

    const formData = new FormData();
    formData.append("image", file);
    formData.append("session_id", SESSION_ID);
    if (text) {
      formData.append("message", text);
    }

    const controller = new AbortController();
    const timeoutId = setTimeout(
      () => controller.abort(),
      VISUAL_SEARCH_TIMEOUT_MS
    );

    try {
      const response = await fetch(`${apiBaseUrl}/api/v1/products/visual-search`, {
        method: "POST",
        headers: { "X-Rentzy-Session-Token": SESSION_TOKEN },
        body: formData,
        signal: controller.signal
      });
      clearTimeout(timeoutId);
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }

      const data = await response.json();
      if (data && data.session_id && data.session_id !== SESSION_ID) {
        SESSION_ID = data.session_id;
        localStorage.setItem(STORAGE_KEY_SESSION, SESSION_ID);
      }
      appendBotResponse(data);
    } catch (err) {
      clearTimeout(timeoutId);
      console.warn("[RentzyWidget:VisualSearch] Primary response failed; checking session history.", err);

      const recoveredResponse = await recoverVisualSearchFromHistory(baselineMessageCount);
      if (recoveredResponse) {
        appendBotResponse(recoveredResponse);
      } else {
        const isTimeout = err && (
          err.name === "AbortError" ||
          String(err).toLowerCase().includes("timeout") ||
          String(err).includes("504")
        );
        const errMsg = isTimeout
          ? "Dạ hệ thống tìm kiếm hình ảnh phản hồi hơi lâu do đường truyền mạng quốc tế. Nàng vui lòng thử gửi lại ảnh sau nhé ạ."
          : "Dạ hiện tại kết nối tìm kiếm hình ảnh đang bận. Nàng vui lòng thử lại sau nhé ạ.";
        appendBotResponse({
          reply_message: errMsg
        });
      }
    } finally {
      clearTimeout(timeoutId);
      hideVisualProgress();
      isSending = false;
      if (sendBtn) sendBtn.disabled = false;
    }
  }

  /* ============================================================
     INITIALIZATION
     ============================================================ */

  function initialize() {
    createWidgetDOM();
    loadChatHistoryIfNeeded();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initialize, { once: true });
  } else {
    initialize();
  }
})();
