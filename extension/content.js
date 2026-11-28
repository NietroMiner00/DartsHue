(() => {
  const STEP_INTERVAL_MS = 300;
  const MUTATION_DEBOUNCE_MS = 120;
  const STUCK_PAUSE_MS = 2000;
  const MAX_MANUAL_CLICKS = 6;
  const MANUAL_CLICK_DELAY_MS = 250;

  let autoVirtualEnabled = true;
  let manualSwitching = false;
  let lastClickAt = 0;
  let lastStateKey = "";
  let stuckCount = 0;
  let pauseUntil = 0;
  let debounceTimer = null;
  let pollTimer = null;
  let observer = null;

  function isContextValid() {
    try {
      return Boolean(typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.id);
    } catch (_) {
      return false;
    }
  }

  function teardown() {
    if (observer) {
      observer.disconnect();
      observer = null;
    }
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    if (debounceTimer) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
  }

  function isVisibleEnabledButton(btn) {
    return Boolean(btn && !btn.disabled && btn.getClientRects().length > 0);
  }

  function findCameraButton() {
    const buttons = document.querySelectorAll("button");
    for (const btn of buttons) {
      if (!isVisibleEnabledButton(btn)) continue;
      if (btn.querySelector('svg[data-icon="camera"], svg.fa-camera')) {
        return btn;
      }
    }
    return null;
  }

  function getCameraState(btn) {
    if (!btn) return null;
    const label = (btn.textContent || "").trim();
    const hasBlobImg = Boolean(
      document.querySelector('[aria-label="Dartboard"] img[src^="blob:"]')
    );
    return {
      active: /^\d+$/.test(label) || hasBlobImg,
      label,
      hasBlobImg,
    };
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function stepSwitchToVirtual() {
    if (!isContextValid()) {
      teardown();
      return;
    }
    if (!autoVirtualEnabled || manualSwitching) return;
    const now = Date.now();
    if (now < pauseUntil) return;
    if (now - lastClickAt < STEP_INTERVAL_MS - 30) return;

    const btn = findCameraButton();
    const state = getCameraState(btn);
    if (!state || !state.active) {
      lastStateKey = "";
      stuckCount = 0;
      pauseUntil = 0;
      return;
    }

    const stateKey = `${state.label}|${state.hasBlobImg}`;
    if (stateKey === lastStateKey) {
      stuckCount += 1;
      if (stuckCount >= 4) {
        pauseUntil = now + STUCK_PAUSE_MS;
        stuckCount = 0;
        console.log("[DartsHue] Camera state unchanged after 4 clicks; pausing 2s", state);
        return;
      }
    } else {
      lastStateKey = stateKey;
      stuckCount = 0;
    }

    lastClickAt = now;
    console.log("[DartsHue] Clicking camera button:", state);
    btn.click();
  }

  async function manualSwitchToVirtual() {
    if (manualSwitching) {
      return { ok: false, error: "Switch already in progress." };
    }
    const initialBtn = findCameraButton();
    if (!initialBtn) {
      return {
        ok: false,
        error: "Camera/board mode button not found on this page.",
      };
    }

    manualSwitching = true;
    try {
      for (let i = 0; i < MAX_MANUAL_CLICKS; i += 1) {
        const currentBtn = findCameraButton();
        const state = getCameraState(currentBtn);
        if (!state || !state.active) {
          return { ok: true };
        }
        console.log("[DartsHue] Manual click:", state);
        currentBtn.click();
        await sleep(MANUAL_CLICK_DELAY_MS);
      }
      const finalState = getCameraState(findCameraButton());
      return { ok: Boolean(!finalState || !finalState.active) };
    } finally {
      manualSwitching = false;
      lastClickAt = Date.now();
      lastStateKey = "";
      stuckCount = 0;
      pauseUntil = 0;
    }
  }

  function scheduleStep() {
    if (!isContextValid()) {
      teardown();
      return;
    }
    if (debounceTimer) return;
    debounceTimer = setTimeout(() => {
      debounceTimer = null;
      stepSwitchToVirtual();
    }, MUTATION_DEBOUNCE_MS);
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

  try {
    if (isContextValid() && chrome.storage && chrome.storage.local) {
      chrome.storage.local.get({ autoVirtualBoard: true }, (res) => {
        if (!isContextValid() || chrome.runtime.lastError) return;
        autoVirtualEnabled = Boolean(res && res.autoVirtualBoard);
        scheduleStep();
      });
    }
  } catch (_) {}

  try {
    if (isContextValid() && chrome.storage && chrome.storage.onChanged) {
      chrome.storage.onChanged.addListener((changes, areaName) => {
        if (!isContextValid()) {
          teardown();
          return;
        }
        if (areaName === "local" && changes.autoVirtualBoard) {
          autoVirtualEnabled = Boolean(changes.autoVirtualBoard.newValue);
          if (autoVirtualEnabled) {
            pauseUntil = 0;
            stuckCount = 0;
            lastStateKey = "";
            scheduleStep();
          }
        }
      });
    }
  } catch (_) {}

  observer = new MutationObserver(() => {
    if (!isContextValid()) {
      teardown();
      return;
    }
    scheduleStep();
  });

  if (document.documentElement) {
    observer.observe(document.documentElement, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ["src", "class"],
    });
  }

  pollTimer = setInterval(stepSwitchToVirtual, STEP_INTERVAL_MS);

  try {
    if (isContextValid() && chrome.runtime && chrome.runtime.onMessage) {
      chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
        if (!isContextValid()) {
          teardown();
          return false;
        }
        if (!msg || !msg.type) return false;

        if (msg.type === "GET_REFRESH_TOKEN") {
          if (window !== window.top) return false;
          const token = getStoredRefreshToken();
          sendResponse({ ok: Boolean(token), token });
          return false;
        }

        if (msg.type === "GET_BOARD_STATUS") {
          const btn = findCameraButton();
          if (window !== window.top && !btn) return false;
          const state = getCameraState(btn);
          sendResponse({
            ok: true,
            hasButton: Boolean(btn),
            active: Boolean(state && state.active),
            label: state ? state.label : "",
            hasBlobImg: Boolean(state && state.hasBlobImg),
          });
          return false;
        }

        if (msg.type === "SWITCH_TO_VIRTUAL_NOW") {
          const btn = findCameraButton();
          if (window !== window.top && !btn) return false;
          manualSwitchToVirtual()
            .then((res) => sendResponse(res))
            .catch((err) => sendResponse({ ok: false, error: err.message }));
          return true;
        }

        return false;
      });
    }
  } catch (_) {}
})();
