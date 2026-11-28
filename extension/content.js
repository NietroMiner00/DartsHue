(() => {
  const EXACT_BUTTON_SELECTOR =
    "#root > div > div.relative.flex-1.min-h-0.flex.flex-col > main > div > div > div.flex-1.flex.flex-col.min-h-0 > div.relative.z-10.flex-1.min-h-0.p-4 > div > div > div.flex.items-center.gap-2.expanded\\:pointer-events-none.expanded\\:absolute.expanded\\:inset-x-0.expanded\\:top-0.expanded\\:z-10 > button";
  const FALLBACK_CONTAINER_SELECTOR = 'div[class*="expanded:pointer-events-none"] > button';

  let lastHandledUrl = null;
  let lastSeenUrl = location.href;
  let isSwitching = false;

  function findBoardModeButton() {
    const exact = document.querySelector(EXACT_BUTTON_SELECTOR);
    if (exact) return exact;

    const candidates = document.querySelectorAll(FALLBACK_CONTAINER_SELECTOR);
    for (const btn of candidates) {
      if (btn.querySelector('svg[data-icon="camera"]')) {
        return btn;
      }
    }
    return null;
  }

  function isInGame() {
    const btn = findBoardModeButton();
    if (!btn) return false;
    const onMatchRoute = location.pathname.includes("/matches");
    const hasBoard = Boolean(document.querySelector('[aria-label="Dartboard"]'));
    return onMatchRoute || hasBoard;
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function clickButtonThreeTimes(btn) {
    if (!btn || isSwitching) return false;
    isSwitching = true;
    try {
      for (let i = 0; i < 3; i += 1) {
        const currentBtn = findBoardModeButton() || btn;
        currentBtn.click();
        if (i < 2) {
          await sleep(150);
        }
      }
      return true;
    } finally {
      isSwitching = false;
    }
  }

  function getStoredRefreshToken() {
    let raw = localStorage.getItem("autodarts_refresh_token");
    if (!raw) return "";
    raw = raw.trim();
    if (raw.startsWith('"') && raw.endsWith('"')) {
      try {
        const parsed = JSON.parse(raw);
        if (typeof parsed === "string") return parsed.trim();
      } catch (_) {}
    }
    return raw;
  }

  async function tryAutoSwitch() {
    if (isSwitching) return;
    const currentUrl = location.pathname + location.search;
    if (lastHandledUrl === currentUrl) return;
    if (!isInGame()) return;

    const { autoVirtualBoard = true } = await chrome.storage.local.get({
      autoVirtualBoard: true,
    });
    if (!autoVirtualBoard) return;

    const btn = findBoardModeButton();
    if (!btn) return;

    lastHandledUrl = currentUrl;
    await clickButtonThreeTimes(btn);
  }

  const observer = new MutationObserver(() => {
    tryAutoSwitch();
  });

  if (document.body) {
    observer.observe(document.body, { childList: true, subtree: true });
  }

  setInterval(() => {
    if (location.href !== lastSeenUrl) {
      lastSeenUrl = location.href;
      lastHandledUrl = null;
    }
    tryAutoSwitch();
  }, 1000);

  tryAutoSwitch();

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || !msg.type) return false;

    if (msg.type === "GET_REFRESH_TOKEN") {
      const token = getStoredRefreshToken();
      sendResponse({ ok: Boolean(token), token });
      return false;
    }

    if (msg.type === "SWITCH_TO_VIRTUAL_NOW") {
      const btn = findBoardModeButton();
      if (!btn) {
        sendResponse({
          ok: false,
          error: "Board mode button not found. Open a match on play.autodarts.com first.",
        });
        return false;
      }
      clickButtonThreeTimes(btn)
        .then((ok) => sendResponse({ ok }))
        .catch((err) => sendResponse({ ok: false, error: err.message }));
      return true;
    }

    return false;
  });
})();

