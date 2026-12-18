"""Exercise the actual Lit widget with deterministic offline API responses."""

from pathlib import Path

from tests.browser_support import run_browser_page


def test_widget_preserves_session_drafts_and_requires_explicit_restart(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = (root / "static/js/rentzy-widget.js").read_text(encoding="utf-8")
    # Keep the production code intact except for offline loading and a private
    # test bridge in the temporary served copy; no test hooks ship to users.
    source = source.replace("import(litCdnUrl)", "import(litLocalUrl)")
    source = source.replace("  async function initialize() {", r'''
  window.widgetProbe = {
    get state() { return { SESSION_ID, SESSION_TOKEN, historyLoaded, sessionExpired, selectedImageFile }; },
    set historyLoaded(value) { historyLoaded = value; },
    set image(file) { selectedImageFile = file; selectedImageDataUrl = "data:image/png;base64,aA=="; },
    loadChatHistoryIfNeeded, sendMessage, sendVisualSearch, submitContactForm, resetChat, openChat,
    get root() { return widgetRoot(); }
  };
  async function initialize() {''')
    bootstrap = r'''
window.RENTZY_API_URL = location.origin;
window.apiMode = "ok";
window.apiCalls = [];
window.createFails = false;
window.createdSessions = 0;
window.sessionGate = null;
window.fetch = async (url, options = {}) => {
  const path = new URL(url, location.href).pathname;
  apiCalls.push({ path, options });
  let status = 200;
  let body = { session_id: "original", session_token: "original-token", chat_history: [], reply_message: "reply", accepted: true };
  if (path.endsWith("/ready")) return new Response(JSON.stringify({status: "ready"}));
  if (path.endsWith("/session")) {
    if (window.sessionGate) await window.sessionGate.promise;
    if (createFails) status = 503;
    body = { session_id: `session-${++createdSessions}`, session_token: `token-${createdSessions}` };
  } else if (apiMode === "network") throw new TypeError("offline");
  else if (apiMode === "timeout") {
    return new Promise((resolve, reject) => options.signal.addEventListener("abort", () => reject(new DOMException("timeout", "AbortError")), {once:true}));
  } else if (apiMode === "invalid-json") return new Response("not-json");
  else if (apiMode === "unavailable") { status = 503; body = {code: "session_store_unavailable"}; }
  else if (apiMode === "expired") { status = 401; body = {code: "session_invalid"}; }
  return new Response(JSON.stringify(body), {status, headers:{"Content-Type":"application/json"}});
};
'''
    checks = r'''
(async () => {
  function check(condition, message) { if (!condition) throw new Error(message); }
  while (!window.widgetProbe || !widgetProbe.root || widgetProbe.root.historyPending) await new Promise(resolve => setTimeout(resolve, 1));
  const p = widgetProbe;
  await p.root.updateComplete;
  try {
    await p.loadChatHistoryIfNeeded();
    const original = p.state.SESSION_ID;
    const token = p.state.SESSION_TOKEN;
    p.root.chatOpen = true;
    p.root.messageItems = ['<div id="old-history">old conversation</div>'];
    p.root.contactFormVisible = true;
    await p.root.updateComplete;
    const input = document.getElementById("rw-input");
    input.value = "draft question";
    const phone = document.getElementById("rw-contact-phone");
    phone.value = "0901234567";
    const image = new File(["image"], "dress.png", {type: "image/png"});
    p.image = image;
    for (const mode of ["unavailable", "network", "invalid-json", "timeout"]) {
      apiMode = mode;
      p.historyLoaded = false;
      const before = apiCalls.filter(c => c.path.endsWith("/session")).length;
      try { await p.loadChatHistoryIfNeeded(); throw new Error("History should fail"); }
      catch (error) { check(error.message !== "History should fail", "Unexpected history success"); }
      check(p.state.SESSION_ID === original && p.state.SESSION_TOKEN === token, "Transient error replaced credentials");
      check(apiCalls.filter(c => c.path.endsWith("/session")).length === before, "Transient error created a new session");
      check(!p.state.historyLoaded && !p.root.historyPending, "Failed history became loaded or stuck");
      check(document.getElementById("old-history"), "History was erased");
      check(input.value === "draft question" && phone.value === "0901234567" && p.state.selectedImageFile === image, "Draft/form/image was lost");
    }
    apiMode = "ok";
    await p.loadChatHistoryIfNeeded();
    check(p.state.historyLoaded, "History did not recover");
    apiMode = "unavailable";
    const count = apiCalls.filter(c => c.path === "/api/v1/chat").length;
    await p.sendMessage("draft question");
    check(input.value === "draft question", "Unavailable request erased draft");
    check(apiCalls.filter(c => c.path === "/api/v1/chat").length === count + 1, "Unavailable request was retried");
    await p.sendVisualSearch(image, "draft question", "data:image/png;base64,aA==");
    check(p.state.selectedImageFile === image && input.value === "draft question", "Unavailable visual search lost draft");
    check(p.root.contactFormVisible && phone.value === "0901234567", "Visual search hid/reset contact form");
    apiMode = "expired";
    await p.sendMessage("draft question");
    await p.root.updateComplete;
    const sessionNewBtn = document.getElementById("rw-session-new");
    const sessionBanner = sessionNewBtn?.closest(".rw-session-banner");
    check(p.state.sessionExpired && sessionNewBtn && sessionBanner, "Expired session has no styled restart banner");
    const btnStyle = getComputedStyle(sessionNewBtn);
    const bannerStyle = getComputedStyle(sessionBanner);
    check(bannerStyle.flexDirection === "column", "Session banner is not column layout");
    check(btnStyle.borderRadius === "999px" && btnStyle.color === "rgb(255, 255, 255)", "Restart button is missing themed style");
    check(p.state.SESSION_ID === original && document.getElementById("old-history"), "401 erased existing conversation");
    createFails = true;
    await p.resetChat();
    check(p.state.SESSION_ID === original && p.state.selectedImageFile === image, "Failed restart replaced credentials or image");
    check(document.getElementById("old-history") && phone.value === "0901234567", "Failed restart erased history/form");
    createFails = false;
    apiMode = "ok";
    let releaseSession;
    window.sessionGate = { promise: new Promise((resolve) => { releaseSession = resolve; }) };
    const resetPromise = p.resetChat();
    await p.root.updateComplete;
    const resetIconBtn = document.getElementById("rw-btn-reset");
    const activeSessionNewBtn = document.getElementById("rw-session-new");
    check(p.root.resetting && resetIconBtn?.classList.contains("rw-is-loading") && resetIconBtn.getAttribute("aria-busy") === "true", "Header reset button missing loading state");
    check(activeSessionNewBtn?.classList.contains("rw-is-loading") && activeSessionNewBtn.querySelector(".rw-btn-spinner") && activeSessionNewBtn.getAttribute("aria-busy") === "true", "Restart button missing loading spinner");
    releaseSession();
    window.sessionGate = null;
    await resetPromise;
    await p.root.updateComplete;
    check(!p.root.resetting && !resetIconBtn?.classList.contains("rw-is-loading"), "Header reset button stayed in loading state");
    check(p.state.SESSION_ID !== original && !p.state.sessionExpired, "Explicit restart failed");
    check(!document.getElementById("old-history") && !p.state.selectedImageFile && input.value === "", "Successful restart did not reset view");
    input.value = "successful message";
    await p.sendMessage("successful message");
    check(input.value === "", "Successful send did not clear draft");
    p.openChat();
    await new Promise(resolve => setTimeout(resolve, 250));
    await p.root.updateComplete;
    check(document.activeElement === input, "Opening widget did not auto-focus text input");
    check(!p.root.quickActionsOpen, "Opening widget/focusing input should not open quick actions");
    const footerContainer = document.getElementById("rw-footer-container");
    footerContainer.dispatchEvent(new Event("pointerenter"));
    input.dispatchEvent(new Event("focus"));
    await p.root.updateComplete;
    check(!p.root.quickActionsOpen, "Hovering footer or focusing input opened quick actions");
    const quickToggle = document.getElementById("rw-quick-toggle-mobile");
    check(quickToggle && getComputedStyle(quickToggle).display === "flex", "Quick toggle button is not visible");
    quickToggle.click();
    await p.root.updateComplete;
    check(p.root.quickActionsOpen && quickToggle.getAttribute("aria-expanded") === "true", "Toggle click did not open quick actions");
    quickToggle.click();
    await p.root.updateComplete;
    check(!p.root.quickActionsOpen && quickToggle.getAttribute("aria-expanded") === "false", "Second toggle click did not close quick actions");
    document.getElementById("result").textContent = "PASS";
  } catch (error) { document.getElementById("result").textContent = "FAIL: " + error.stack; }
})();
'''
    routes = {
        "/": ('<!doctype html><meta charset="utf-8"><pre id="result">PENDING</pre>'
               '<script src="/bootstrap.js"></script><script src="/static/js/rentzy-widget.js"></script>'
               '<script src="/checks.js"></script>', "text/html; charset=utf-8"),
        "/bootstrap.js": (bootstrap, "text/javascript; charset=utf-8"),
        "/checks.js": (checks, "text/javascript; charset=utf-8"),
        "/static/js/rentzy-widget.js": (source, "text/javascript; charset=utf-8"),
        "/static/vendor/lit-all.min.js": ((root / "static/vendor/lit-all.min.js").read_bytes(), "text/javascript"),
        "/static/css/rentzy-widget.css": ((root / "static/css/rentzy-widget.css").read_bytes(), "text/css"),
    }
    run_browser_page(tmp_path, routes)


def test_widget_renders_independent_product_availability_badges(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = (root / "static/js/rentzy-widget.js").read_text(encoding="utf-8")
    source = source.replace("import(litCdnUrl)", "import(litLocalUrl)")
    source = source.replace("  async function initialize() {", r'''
  window.widgetProbe = {
    appendBotResponse,
    get root() { return widgetRoot(); }
  };
  async function initialize() {''')
    bootstrap = r'''
window.RENTZY_API_URL = location.origin;
window.fetch = async (url) => {
  const path = new URL(url, location.href).pathname;
  if (path.endsWith("/ready")) return new Response(JSON.stringify({status: "ready"}));
  if (path.endsWith("/session")) return new Response(JSON.stringify({session_id: "s-avail", session_token: "t-avail"}));
  return new Response(JSON.stringify({chat_history: []}));
};
'''
    checks = r'''
(async () => {
  function check(condition, message) { if (!condition) throw new Error(message); }
  while (!window.widgetProbe || !widgetProbe.root) await new Promise(resolve => setTimeout(resolve, 1));
  await widgetProbe.root.updateComplete;
  try {
    widgetProbe.appendBotResponse({
      visual_result_type: "similar_match",
      reply_message: "Mình tìm thấy các mẫu gần giống ảnh bạn gửi.",
      products: [
        { product_id: "1", name: "Đầm Có Sẵn", rental_price: 300000, available_sizes: ["M"], similarity_score: 0.88, is_coming: false, availability_status: "available" },
        { product_id: "2", name: "Đầm Sắp Về", rental_price: 450000, available_sizes: ["S"], similarity_score: 0.84, is_coming: true, availability_status: "coming_soon" }
      ],
      recommendation_products: [
        { product_id: "3", name: "Gợi Ý Sắp Về", rental_price: 500000, available_sizes: ["L"], similarity_score: 0.70, is_coming: true, recommendation_reason: "Gợi ý tương đồng" },
        { product_id: "4", name: "Gợi Ý Chưa Rõ", rental_price: 550000, available_sizes: [], similarity_score: 0.65, is_coming: null, availability_status: null, recommendation_reason: "Gợi ý tương đồng" }
      ]
    });
    await widgetProbe.root.updateComplete;
    const cards = Array.from(document.querySelectorAll(".rw-product-card"));
    check(cards.length === 4, "Expected 4 rendered product cards, got " + cards.length);
    const badgeText = (card) => card.querySelector(".rw-product-availability")?.textContent?.trim() || null;
    check(badgeText(cards[0]) === "Có sẵn", "Card 0 missing Có sẵn badge");
    check(cards[0].querySelector(".rw-availability-available") !== null, "Card 0 missing available class");
    check(badgeText(cards[1]) === "Hàng sắp về", "Card 1 missing Hàng sắp về badge");
    check(cards[1].querySelector(".rw-availability-coming_soon") !== null, "Card 1 missing coming_soon class");
    check(badgeText(cards[2]) === "Hàng sắp về", "Rec card 2 missing Hàng sắp về badge");
    check(badgeText(cards[3]) === null, "Rec card 3 with null status should not render availability badge");
    document.getElementById("result").textContent = "PASS";
  } catch (error) { document.getElementById("result").textContent = "FAIL: " + error.stack; }
})();
'''
    routes = {
        "/": ('<!doctype html><meta charset="utf-8"><pre id="result">PENDING</pre>'
               '<script src="/bootstrap.js"></script><script src="/static/js/rentzy-widget.js"></script>'
               '<script src="/checks.js"></script>', "text/html; charset=utf-8"),
        "/bootstrap.js": (bootstrap, "text/javascript; charset=utf-8"),
        "/checks.js": (checks, "text/javascript; charset=utf-8"),
        "/static/js/rentzy-widget.js": (source, "text/javascript; charset=utf-8"),
        "/static/vendor/lit-all.min.js": ((root / "static/vendor/lit-all.min.js").read_bytes(), "text/javascript"),
        "/static/css/rentzy-widget.css": ((root / "static/css/rentzy-widget.css").read_bytes(), "text/css"),
    }
    run_browser_page(tmp_path, routes)


def test_widget_hides_image_preview_while_sending_and_restores_on_error(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = (root / "static/js/rentzy-widget.js").read_text(encoding="utf-8")
    source = source.replace("import(litCdnUrl)", "import(litLocalUrl)")
    source = source.replace("  async function initialize() {", r'''
  window.widgetProbe = {
    get state() { return { selectedImageFile }; },
    set image(file) { selectedImageFile = file; selectedImageDataUrl = "data:image/png;base64,aA=="; },
    sendVisualSearch,
    get root() { return widgetRoot(); }
  };
  async function initialize() {''')
    bootstrap = r'''
window.RENTZY_API_URL = location.origin;
window.visualGate = null;
window.visualMode = "error";
window.fetch = async (url) => {
  const path = new URL(url, location.href).pathname;
  if (path.endsWith("/ready")) return new Response(JSON.stringify({status: "ready"}));
  if (path.endsWith("/session")) return new Response(JSON.stringify({session_id: "s-prev", session_token: "t-prev"}));
  if (path.endsWith("/history/s-prev")) return new Response(JSON.stringify({chat_history: []}));
  if (path.endsWith("/products/visual-search")) {
    if (window.visualGate) await window.visualGate.promise;
    if (visualMode === "error") return new Response(JSON.stringify({detail: "error"}), {status: 500, headers: {"Content-Type": "application/json"}});
    return new Response(JSON.stringify({visual_result_type: "exact_match", reply_message: "ok", products: []}), {status: 200, headers: {"Content-Type": "application/json"}});
  }
  return new Response(JSON.stringify({chat_history: []}));
};
'''
    checks = r'''
(async () => {
  function check(condition, message) { if (!condition) throw new Error(message); }
  while (!window.widgetProbe || !widgetProbe.root) await new Promise(resolve => setTimeout(resolve, 1));
  const p = widgetProbe;
  await p.root.updateComplete;
  try {
    p.root.chatOpen = true;
    const image = new File(["image"], "dress.png", {type: "image/png"});
    p.image = image;
    p.root.attachmentPreview = { url: "data:image/png;base64,aA==", name: "dress.png" };
    await p.root.updateComplete;
    check(document.getElementById("rw-attachment-preview") !== null, "Preview should be visible before send");

    let releaseFetch;
    window.visualGate = { promise: new Promise((resolve) => { releaseFetch = resolve; }) };
    const failPromise = p.sendVisualSearch(image, "", "data:image/png;base64,aA==");
    await p.root.updateComplete;
    check(p.root.attachmentPreview === null && document.getElementById("rw-attachment-preview") === null, "Preview should hide while sending");

    releaseFetch();
    window.visualGate = null;
    await failPromise;
    await p.root.updateComplete;
    check(p.root.attachmentPreview?.name === "dress.png" && document.getElementById("rw-attachment-preview") !== null, "Preview should restore after error");

    visualMode = "ok";
    await p.sendVisualSearch(image, "", "data:image/png;base64,aA==");
    await p.root.updateComplete;
    check(p.root.attachmentPreview === null && p.state.selectedImageFile === null && document.getElementById("rw-attachment-preview") === null, "Preview should stay hidden after success");
    document.getElementById("result").textContent = "PASS";
  } catch (error) { document.getElementById("result").textContent = "FAIL: " + error.stack; }
})();
'''
    routes = {
        "/": ('<!doctype html><meta charset="utf-8"><pre id="result">PENDING</pre>'
               '<script src="/bootstrap.js"></script><script src="/static/js/rentzy-widget.js"></script>'
               '<script src="/checks.js"></script>', "text/html; charset=utf-8"),
        "/bootstrap.js": (bootstrap, "text/javascript; charset=utf-8"),
        "/checks.js": (checks, "text/javascript; charset=utf-8"),
        "/static/js/rentzy-widget.js": (source, "text/javascript; charset=utf-8"),
        "/static/vendor/lit-all.min.js": ((root / "static/vendor/lit-all.min.js").read_bytes(), "text/javascript"),
        "/static/css/rentzy-widget.css": ((root / "static/css/rentzy-widget.css").read_bytes(), "text/css"),
    }
    run_browser_page(tmp_path, routes)


def test_widget_renders_knowledge_source_assets_and_lightbox(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = (root / "static/js/rentzy-widget.js").read_text(encoding="utf-8")
    source = source.replace("import(litCdnUrl)", "import(litLocalUrl)")
    source = source.replace("  async function initialize() {", r'''
  window.widgetProbe = {
    appendBotResponse,
    get root() { return widgetRoot(); }
  };
  async function initialize() {''')
    tiny_svg = '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"><rect width="20" height="20" fill="#d94f62"/></svg>'
    bootstrap = r'''
window.RENTZY_API_URL = location.origin;
window.fetch = async (url) => {
  const path = new URL(url, location.href).pathname;
  if (path.endsWith("/ready")) return new Response(JSON.stringify({status: "ready"}));
  if (path.endsWith("/session")) return new Response(JSON.stringify({session_id: "s-asset", session_token: "t-asset"}));
  if (path.endsWith("/history/s-asset")) return new Response(JSON.stringify({chat_history: []}));
  return new Response(JSON.stringify({chat_history: []}));
};
'''
    checks = r'''
(async () => {
  function check(condition, message) { if (!condition) throw new Error(message); }
  while (!window.widgetProbe || !widgetProbe.root) await new Promise(resolve => setTimeout(resolve, 1));
  const p = widgetProbe;
  await p.root.updateComplete;
  try {
    p.root.chatOpen = true;
    p.appendBotResponse({
      reply_message: "Dạ Rentzy gửi bạn thông tin gói ưu đãi ạ.",
      sources: [
        { document_title: "Gói ưu đãi <script>x</script>", asset_urls: ["/api/v1/knowledge/assets/a1", "/api/v1/knowledge/assets/a1"] },
        { document_title: "Phí ship", asset_urls: ["/api/v1/knowledge/assets/a2", "/api/v1/knowledge/assets/a3"] },
        { document_title: "Bad", asset_urls: ["javascript:alert(1)"] }
      ]
    });
    await p.root.updateComplete;
    const cards = [...document.querySelectorAll(".rw-knowledge-asset-card")];
    check(cards.length === 2, "Expected deduplicated cap of 2 knowledge asset cards");
    check(!document.querySelector(".rw-knowledge-assets script"), "HTML title must stay escaped");
    cards[0].click();
    const lightbox = document.getElementById("rw-knowledge-lightbox");
    check(lightbox !== null && lightbox.querySelector("img")?.src.endsWith("/api/v1/knowledge/assets/a1"), "Lightbox should open selected image");
    lightbox.querySelector(".rw-lightbox-close").click();
    check(document.getElementById("rw-knowledge-lightbox") === null, "Lightbox should close");
    document.getElementById("result").textContent = "PASS";
  } catch (error) { document.getElementById("result").textContent = "FAIL: " + error.stack; }
})();
'''
    routes = {
        "/": ('<!doctype html><meta charset="utf-8"><pre id="result">PENDING</pre>'
               '<script src="/bootstrap.js"></script><script src="/static/js/rentzy-widget.js"></script>'
               '<script src="/checks.js"></script>', "text/html; charset=utf-8"),
        "/bootstrap.js": (bootstrap, "text/javascript; charset=utf-8"),
        "/checks.js": (checks, "text/javascript; charset=utf-8"),
        "/api/v1/knowledge/assets/a1": (tiny_svg, "image/svg+xml"),
        "/api/v1/knowledge/assets/a2": (tiny_svg, "image/svg+xml"),
        "/api/v1/knowledge/assets/a3": (tiny_svg, "image/svg+xml"),
        "/static/js/rentzy-widget.js": (source, "text/javascript; charset=utf-8"),
        "/static/vendor/lit-all.min.js": ((root / "static/vendor/lit-all.min.js").read_bytes(), "text/javascript"),
        "/static/css/rentzy-widget.css": ((root / "static/css/rentzy-widget.css").read_bytes(), "text/css"),
    }
    run_browser_page(tmp_path, routes)


def test_widget_burst_debounce_and_serial_fifo_queue(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = (root / "static/js/rentzy-widget.js").read_text(encoding="utf-8")
    source = source.replace("import(litCdnUrl)", "import(litLocalUrl)")
    source = source.replace("  async function initialize() {", r'''
  window.widgetProbe = {
    handleSend,
    get root() { return widgetRoot(); }
  };
  async function initialize() {''')
    bootstrap = r'''
window.RENTZY_API_URL = location.origin;
window.chatCalls = [];
window.inFlight = 0;
window.maxConcurrent = 0;
window.firstChatGate = null;
window.fetch = async (url, init = {}) => {
  const path = new URL(url, location.href).pathname;
  if (path.endsWith("/ready")) return new Response(JSON.stringify({status: "ready"}));
  if (path.endsWith("/session")) return new Response(JSON.stringify({session_id: "s-burst", session_token: "t-burst"}));
  if (path.endsWith("/history/s-burst")) return new Response(JSON.stringify({chat_history: []}));
  if (path.endsWith("/chat")) {
    const body = JSON.parse(init.body || "{}");
    window.chatCalls.push(body);
    window.inFlight += 1;
    window.maxConcurrent = Math.max(window.maxConcurrent, window.inFlight);
    if (window.chatCalls.length === 1 && window.firstChatGate) {
      await window.firstChatGate.promise;
    }
    window.inFlight -= 1;
    return new Response(JSON.stringify({
      session_id: "s-burst",
      intent: "general",
      intent_title: "Chung",
      reply_message: "Trả lời: " + (body.message || ""),
      reply_segments: ["Trả lời: " + (body.message || "")],
      actions: []
    }), {status: 200, headers: {"Content-Type": "application/json"}});
  }
  return new Response(JSON.stringify({chat_history: []}));
};
'''
    checks = r'''
(async () => {
  function check(condition, message) { if (!condition) throw new Error(message); }
  const wait = (ms) => new Promise(resolve => setTimeout(resolve, ms));
  while (!window.widgetProbe || !widgetProbe.root || widgetProbe.root.historyPending) await wait(5);
  const p = widgetProbe;
  await p.root.updateComplete;
  try {
    p.root.chatOpen = true;
    await p.root.updateComplete;
    const input = document.getElementById("rw-input");
    const sendBtn = document.getElementById("rw-send");

    let releaseFirst;
    window.firstChatGate = { promise: new Promise((resolve) => { releaseFirst = resolve; }) };

    // Bubble 1 via handleSend -> clears input immediately, keeps button unlocked
    input.value = "Gói này giá sao?";
    p.handleSend();
    await p.root.updateComplete;
    check(input.value === "", "Input should clear immediately after queuing burst bubble 1");
    check(!sendBtn.disabled, "Send button must stay unlocked during burst/sending");
    check(window.chatCalls.length === 0, "Should debounce instead of sending immediately");

    // Simulate active slow typing within idle debounce (700ms < 1200ms) so timer extends while user types Bubble 2
    await wait(700);
    input.value = "Tôi áp dụng";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await wait(800); // > 1200ms since bubble 1, but user is actively typing bubble 2!
    check(window.chatCalls.length === 0, "Should wait while user has draft/recent typing activity");

    input.value = "Tôi áp dụng vào trường hợp của tôi được không?";
    p.handleSend();
    await p.root.updateComplete;
    check(document.querySelectorAll(".rw-msg-user.rw-msg-grouped").length === 1, "Second user burst bubble should be grouped");

    // Wait past idle debounce after Bubble 2 -> coalesced into 1 HTTP request
    await wait(1450);
    check(window.chatCalls.length === 1, "Expected 1 coalesced chat call, got " + window.chatCalls.length);
    check(JSON.stringify(window.chatCalls[0].burst_messages) === JSON.stringify([
      "Gói này giá sao?",
      "Tôi áp dụng vào trường hợp của tôi được không?"
    ]), "Expected ordered burst_messages payload");
    check(window.inFlight === 1, "First request should still be in-flight while gated");

    // While first request is STILL in-flight, user fires 4 rapid messages -> immediate flush to FIFO queue (no parallel fetch!)
    for (let i = 1; i <= 4; i++) {
      input.value = "Ý " + i;
      p.handleSend();
    }
    await wait(50);
    check(window.chatCalls.length === 1, "Second batch must wait in FIFO queue while first request is active");
    check(window.maxConcurrent === 1, "Never allow overlapping /chat requests");

    releaseFirst();
    await wait(250);
    check(window.chatCalls.length === 2, "Queued burst should dispatch serially after first completes");
    check(window.maxConcurrent === 1, "FIFO queue must maintain maxConcurrent === 1");
    check(window.chatCalls[1].burst_messages.length === 4, "4-message burst should flush cleanly together");

    document.getElementById("result").textContent = "PASS";
  } catch (error) { document.getElementById("result").textContent = "FAIL: " + error.stack; }
})();
'''
    routes = {
        "/": ('<!doctype html><meta charset="utf-8"><pre id="result">PENDING</pre>'
               '<script src="/bootstrap.js"></script><script src="/static/js/rentzy-widget.js"></script>'
               '<script src="/checks.js"></script>', "text/html; charset=utf-8"),
        "/bootstrap.js": (bootstrap, "text/javascript; charset=utf-8"),
        "/checks.js": (checks, "text/javascript; charset=utf-8"),
        "/static/js/rentzy-widget.js": (source, "text/javascript; charset=utf-8"),
        "/static/vendor/lit-all.min.js": ((root / "static/vendor/lit-all.min.js").read_bytes(), "text/javascript"),
        "/static/css/rentzy-widget.css": ((root / "static/css/rentzy-widget.css").read_bytes(), "text/css"),
    }
    run_browser_page(tmp_path, routes)


def test_widget_paced_segmented_delivery_and_history_restore(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = (root / "static/js/rentzy-widget.js").read_text(encoding="utf-8")
    source = source.replace("import(litCdnUrl)", "import(litLocalUrl)")
    source = source.replace("  async function initialize() {", r'''
  window.widgetProbe = {
    deliverBotResponsePaced,
    flushActiveBotDelivery,
    renderChatHistoryMessages,
    get root() { return widgetRoot(); }
  };
  async function initialize() {''')
    tiny_svg = '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"><rect width="20" height="20" fill="#d94f62"/></svg>'
    bootstrap = r'''
window.RENTZY_API_URL = location.origin;
window.fetch = async (url) => {
  const path = new URL(url, location.href).pathname;
  if (path.endsWith("/ready")) return new Response(JSON.stringify({status: "ready"}));
  if (path.endsWith("/session")) return new Response(JSON.stringify({session_id: "s-seg", session_token: "t-seg"}));
  if (path.endsWith("/history/s-seg")) return new Response(JSON.stringify({chat_history: []}));
  return new Response(JSON.stringify({chat_history: []}));
};
'''
    checks = r'''
(async () => {
  function check(condition, message) { if (!condition) throw new Error(message); }
  const wait = (ms) => new Promise(resolve => setTimeout(resolve, ms));
  while (!window.widgetProbe || !widgetProbe.root || widgetProbe.root.historyPending) await wait(5);
  const p = widgetProbe;
  await p.root.updateComplete;
  try {
    p.root.chatOpen = true;
    await p.root.updateComplete;

    const pacedPromise = p.deliverBotResponsePaced({
      reply_message: "Mẫu đầm đỏ có giá 350.000đ.\n\nGói 3.900.000đ giảm 10% đơn thuê.",
      reply_segments: [
        "Mẫu đầm đỏ có giá 350.000đ.",
        "Gói 3.900.000đ giảm 10% đơn thuê."
      ],
      reply_segment_attachments: [
        ["products"],
        ["knowledge_assets", "suggested_options"]
      ],
      products: [
        { product_id: "11", name: "Đầm đỏ", rental_price: 350000, available_sizes: ["M"], is_coming: false, availability_status: "available" }
      ],
      sources: [
        { document_title: "Gói ưu đãi", asset_urls: ["/api/v1/knowledge/assets/a1"] }
      ],
      suggested_options: ["Đồng ý tư vấn"]
    });

    await wait(50);
    await p.root.updateComplete;
    let botMsgs = [...document.querySelectorAll(".rw-msg-bot")];
    // Initial welcome bubble + segment 0 bubble
    check(botMsgs.length === 2, "Segment 0 should render first before segment 1 finishes typing pause, got " + botMsgs.length);
    check(botMsgs[1].querySelector(".rw-product-card") !== null, "Product card should attach to segment 0");
    check(botMsgs[1].querySelector(".rw-knowledge-asset-card") === null, "Knowledge card should wait for segment 1");

    // Flush active pacing early and ensure remaining segment attaches cleanly
    p.flushActiveBotDelivery();
    await pacedPromise;
    await p.root.updateComplete;
    botMsgs = [...document.querySelectorAll(".rw-msg-bot")];
    check(botMsgs.length === 3, "Flushed delivery should show welcome + 2 bot segments, got " + botMsgs.length);
    check(botMsgs[2].classList.contains("rw-msg-grouped"), "Continuation segment should use rw-msg-grouped");
    check(botMsgs[2].querySelector(".rw-bot-icon-spacer") !== null, "Continuation segment should align using spacer");
    check(botMsgs[2].querySelector(".rw-knowledge-asset-card") !== null, "Knowledge card should attach to segment 1");
    check(botMsgs[2].querySelector(".rw-pill-btn") !== null, "Suggested options should attach to final segment");

    // F5 history reload restores consecutive user bubbles + segmented assistant bubbles synchronously
    p.renderChatHistoryMessages([
      { role: "user", content: "Tin hỏi 1" },
      { role: "user", content: "Tin hỏi 2" },
      { role: "assistant", content: "Đoạn trả lời 1\n\nĐoạn trả lời 2", segments: ["Đoạn trả lời 1", "Đoạn trả lời 2"], products: [] }
    ]);
    await p.root.updateComplete;
    check(document.querySelectorAll(".rw-msg-user").length === 2, "History restore should preserve both user bubbles");
    check(document.querySelectorAll(".rw-msg-user.rw-msg-grouped").length === 1, "Second restored user bubble should be grouped");
    check(document.querySelectorAll(".rw-msg-bot").length === 2, "History restore should recreate 2 assistant segment bubbles");

    document.getElementById("result").textContent = "PASS";
  } catch (error) { document.getElementById("result").textContent = "FAIL: " + error.stack; }
})();
'''
    routes = {
        "/": ('<!doctype html><meta charset="utf-8"><pre id="result">PENDING</pre>'
               '<script src="/bootstrap.js"></script><script src="/static/js/rentzy-widget.js"></script>'
               '<script src="/checks.js"></script>', "text/html; charset=utf-8"),
        "/bootstrap.js": (bootstrap, "text/javascript; charset=utf-8"),
        "/checks.js": (checks, "text/javascript; charset=utf-8"),
        "/api/v1/knowledge/assets/a1": (tiny_svg, "image/svg+xml"),
        "/static/js/rentzy-widget.js": (source, "text/javascript; charset=utf-8"),
        "/static/vendor/lit-all.min.js": ((root / "static/vendor/lit-all.min.js").read_bytes(), "text/javascript"),
        "/static/css/rentzy-widget.css": ((root / "static/css/rentzy-widget.css").read_bytes(), "text/css"),
    }
    run_browser_page(tmp_path, routes)


def test_widget_renders_markdown_tables_and_prevents_xss(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = (root / "static/js/rentzy-widget.js").read_text(encoding="utf-8")
    source = source.replace("import(litCdnUrl)", "import(litLocalUrl)")
    source = source.replace("  async function initialize() {", r'''
  window.widgetProbe = {
    appendBotResponse,
    get root() { return widgetRoot(); }
  };
  async function initialize() {''')
    bootstrap = r'''
window.RENTZY_API_URL = location.origin;
window.fetch = async (url) => {
  const path = new URL(url, location.href).pathname;
  if (path.endsWith("/ready")) return new Response(JSON.stringify({status: "ready"}));
  if (path.endsWith("/session")) return new Response(JSON.stringify({session_id: "s-tbl", session_token: "t-tbl"}));
  if (path.endsWith("/history/s-tbl")) return new Response(JSON.stringify({chat_history: []}));
  return new Response(JSON.stringify({chat_history: []}));
};
'''
    checks = r'''
(async () => {
  function check(condition, message) { if (!condition) throw new Error(message); }
  while (!window.widgetProbe || !widgetProbe.root) await new Promise(resolve => setTimeout(resolve, 5));
  const p = widgetProbe;
  await p.root.updateComplete;
  try {
    p.root.chatOpen = true;
    p.appendBotResponse({
      reply_message: [
        "Dạ, Rentzy hiện có các gói Membership thành viên sau đây:",
        "| Tên gói | Hạn mức đơn đầu tiên | Giảm giá | Voucher sinh nhật |",
        "| :--- | :---: | ---: | :--- |",
        "| **Gói 3.900.000đ** | Tối đa 2.500.000đ | 10% | Không có |",
        "| Gói 4.900.000đ | Tối đa 3.500.000đ | 20% | 300.000đ <img src=x onerror=\"window.tableXss=true\"> |",
        "Lưu ý: Thời hạn sử dụng gói là 2 năm."
      ].join("\n")
    });
    await p.root.updateComplete;

    const wrap = document.querySelector(".rw-md-table-wrap");
    const table = wrap?.querySelector("table.rw-md-table");
    check(wrap !== null && table !== null, "Markdown table wrapper and table element must render");
    const ths = [...table.querySelectorAll("thead th")];
    const rows = [...table.querySelectorAll("tbody tr")];
    check(ths.length === 4, "Expected 4 table headers, got " + ths.length);
    check(rows.length === 2, "Expected 2 table body rows, got " + rows.length);
    check(ths[1].classList.contains("rw-td-center"), "Center separator should apply rw-td-center");
    check(ths[2].classList.contains("rw-td-right"), "Right separator should apply rw-td-right");
    check(rows[0].querySelector("td strong")?.textContent === "Gói 3.900.000đ", "Inline bold inside cell should render");
    check(table.querySelector("br") === null, "Table markup must not contain injected <br> tags");
    check(!document.body.innerText.includes(":---"), "Raw separator text should not leak into DOM");
    check(!window.tableXss && table.querySelector("img") === null, "XSS payload inside table cell must stay escaped");
    check(document.querySelector(".rw-note-box") !== null, "Trailing note callout should still render below table");

    document.getElementById("result").textContent = "PASS";
  } catch (error) { document.getElementById("result").textContent = "FAIL: " + error.stack; }
})();
'''
    routes = {
        "/": ('<!doctype html><meta charset="utf-8"><pre id="result">PENDING</pre>'
               '<script src="/bootstrap.js"></script><script src="/static/js/rentzy-widget.js"></script>'
               '<script src="/checks.js"></script>', "text/html; charset=utf-8"),
        "/bootstrap.js": (bootstrap, "text/javascript; charset=utf-8"),
        "/checks.js": (checks, "text/javascript; charset=utf-8"),
        "/static/js/rentzy-widget.js": (source, "text/javascript; charset=utf-8"),
        "/static/vendor/lit-all.min.js": ((root / "static/vendor/lit-all.min.js").read_bytes(), "text/javascript"),
        "/static/css/rentzy-widget.css": ((root / "static/css/rentzy-widget.css").read_bytes(), "text/css"),
    }
    run_browser_page(tmp_path, routes)


def test_widget_locks_all_inputs_when_session_expired_without_auto_reset(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = (root / "static/js/rentzy-widget.js").read_text(encoding="utf-8")
    source = source.replace("import(litCdnUrl)", "import(litLocalUrl)")
    source = source.replace("  async function initialize() {", r'''
  window.widgetProbe = {
    get state() { return { SESSION_ID, SESSION_TOKEN, sessionExpired, selectedImageFile }; },
    set image(file) {
      selectedImageFile = file;
      selectedImageDataUrl = "data:image/png;base64,aA==";
      const root = widgetRoot();
      if (root) root.attachmentPreview = { url: selectedImageDataUrl, name: file.name };
    },
    appendBotResponse,
    sendMessage,
    sendVisualSearch,
    resetChat,
    get root() { return widgetRoot(); }
  };
  async function initialize() {''')
    bootstrap = r'''
window.RENTZY_API_URL = location.origin;
window.apiCalls = [];
window.expireNext = false;
window.fetch = async (url, options = {}) => {
  const path = new URL(url, location.href).pathname;
  apiCalls.push({ path, options });
  if (path.endsWith("/ready")) return new Response(JSON.stringify({status: "ready"}));
  if (path.endsWith("/session")) {
    const idx = apiCalls.filter(c => c.path.endsWith("/session")).length;
    return new Response(JSON.stringify({session_id: `sess-${idx}`, session_token: `tok-${idx}`}));
  }
  if (path.includes("/history/")) return new Response(JSON.stringify({chat_history: []}));
  if (window.expireNext) {
    return new Response(JSON.stringify({code: "session_invalid"}), {status: 401, headers: {"Content-Type": "application/json"}});
  }
  return new Response(JSON.stringify({reply_message: "ok", suggested_options: ["Đồng ý tư vấn"], offer_contact: true}));
};
'''
    checks = r'''
(async () => {
  function check(condition, message) { if (!condition) throw new Error(message); }
  while (!window.widgetProbe || !widgetProbe.root || widgetProbe.root.historyPending) await new Promise(resolve => setTimeout(resolve, 5));
  const p = widgetProbe;
  await p.root.updateComplete;
  try {
    p.root.chatOpen = true;
    await p.sendMessage("xin chào");
    await p.root.updateComplete;

    const input = document.getElementById("rw-input");
    const phone = document.getElementById("rw-contact-phone");
    const image = new File(["img"], "look.png", {type: "image/png"});
    input.value = "câu hỏi dở";
    phone.value = "0901234567";
    p.image = image;
    await p.root.updateComplete;

    window.expireNext = true;
    await p.sendMessage("kích hoạt hết hạn");
    await p.root.updateComplete;

    check(p.state.sessionExpired === true && p.root.sessionExpired === true, "Session should be marked expired");
    const chatWindow = document.getElementById("rw-window");
    check(chatWindow.classList.contains("rw-session-expired"), "Window should carry rw-session-expired class");
    check(input.disabled === true, "Input box must be disabled on expiry");
    check(input.value === "câu hỏi dở", "Draft text must be preserved when locked");
    check(document.getElementById("rw-send").disabled === true, "Send button must be disabled");
    check(document.getElementById("rw-attach-btn").disabled === true, "Attach button must be disabled");
    check(document.getElementById("rw-quick-toggle-mobile").disabled === true, "Quick actions toggle must be disabled");
    check(document.getElementById("rw-attachment-remove").disabled === true, "Attachment remove button must be disabled");
    check(phone.disabled === true && phone.value === "0901234567", "Contact phone input must be disabled and preserve value");
    check(document.getElementById("rw-contact-later").disabled === true, "Contact dismiss button must be disabled");
    check(document.querySelector("#rw-contact-form button[type='submit']").disabled === true, "Contact submit button must be disabled");
    check(document.getElementById("rw-session-new").disabled === false, "Explicit restart button must stay enabled");

    const callsBefore = apiCalls.length;
    const msgCountBefore = p.root.messageItems.length;
    input.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
    document.getElementById("rw-quick-toggle-mobile").click();
    document.querySelector(".rw-pill-btn")?.click();
    document.getElementById("rw-welcome-upload-hero")?.click();
    document.getElementById("rw-attachment-remove")?.click();
    await p.sendMessage("thử gửi tiếp");
    await p.sendVisualSearch(image, "thử ảnh", "data:image/png;base64,aA==");
    document.getElementById("rw-contact-form")?.dispatchEvent(new Event("submit", {bubbles: true, cancelable: true}));
    await p.root.updateComplete;

    check(apiCalls.length === callsBefore, "No chat, visual-search, contact, or session calls allowed while expired");
    check(p.root.messageItems.length === msgCountBefore, "No new user or error messages should appear while locked");
    check(p.state.selectedImageFile === image, "Attachment must remain intact until explicit reset");
    check(!p.root.quickActionsOpen, "Quick actions must remain closed while expired");

    window.expireNext = false;
    document.getElementById("rw-session-new").click();
    while (p.state.sessionExpired || p.root.resetting) await new Promise(resolve => setTimeout(resolve, 10));
    await p.root.updateComplete;

    check(input.disabled === false, "Input box must unlock after explicit reset");
    check(document.getElementById("rw-attach-btn").disabled === false, "Attach button must unlock after reset");
    check(document.getElementById("rw-quick-toggle-mobile").disabled === false, "Quick toggle must unlock after reset");

    document.getElementById("result").textContent = "PASS";
  } catch (error) { document.getElementById("result").textContent = "FAIL: " + error.stack; }
})();
'''
    routes = {
        "/": ('<!doctype html><meta charset="utf-8"><pre id="result">PENDING</pre>'
               '<script src="/bootstrap.js"></script><script src="/static/js/rentzy-widget.js"></script>'
               '<script src="/checks.js"></script>', "text/html; charset=utf-8"),
        "/bootstrap.js": (bootstrap, "text/javascript; charset=utf-8"),
        "/checks.js": (checks, "text/javascript; charset=utf-8"),
        "/static/js/rentzy-widget.js": (source, "text/javascript; charset=utf-8"),
        "/static/vendor/lit-all.min.js": ((root / "static/vendor/lit-all.min.js").read_bytes(), "text/javascript"),
        "/static/css/rentzy-widget.css": ((root / "static/css/rentzy-widget.css").read_bytes(), "text/css"),
    }
    run_browser_page(tmp_path, routes)
