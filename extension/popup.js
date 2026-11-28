function normalizeServerUrl(url) {
  let clean = String(url || "").trim().replace(/\/+$/, "");
  if (clean && !/^https?:\/\//i.test(clean)) {
    clean = "http://" + clean;
  }
  return clean;
}

function setFeedback(text, kind) {
  const el = document.getElementById("feedback");
  el.textContent = text || "";
  el.className = "feedback" + (kind ? " " + kind : "");
}

function setStatusIndicator(dotId, labelId, dotClass, text) {
  document.getElementById(dotId).className = "dot " + dotClass;
  document.getElementById(labelId).textContent = text;
}

async function findAutodartsTab() {
  const active = await chrome.tabs.query({ active: true, currentWindow: true });
  if (active[0] && active[0].url && active[0].url.startsWith("https://play.autodarts.com/")) {
    return active[0];
  }
  const anyTabs = await chrome.tabs.query({ url: "https://play.autodarts.com/*" });
  return anyTabs[0] || null;
}

async function readTokenFromAutodartsTab() {
  const tab = await findAutodartsTab();
  if (!tab) {
    return { ok: false, error: "Open play.autodarts.com in a tab first." };
  }
  try {
    const resp = await chrome.tabs.sendMessage(tab.id, { type: "GET_REFRESH_TOKEN" });
    if (!resp || !resp.ok || !resp.token) {
      return { ok: false, error: "No autodarts_refresh_token found in localStorage." };
    }
    return { ok: true, token: resp.token, tabId: tab.id };
  } catch (_) {
    return { ok: false, error: "Reload the play.autodarts.com tab and try again." };
  }
}

async function refreshPopupStatus() {
  const tokenRes = await readTokenFromAutodartsTab();
  if (tokenRes.ok) {
    setStatusIndicator("dot-token", "lbl-token", "ok", "Ready");
  } else {
    setStatusIndicator("dot-token", "lbl-token", "warn", "Not found");
  }

  const tab = await findAutodartsTab();
  if (!tab) {
    setStatusIndicator("dot-board", "lbl-board", "warn", "No tab");
  } else {
    try {
      const boardRes = await chrome.tabs.sendMessage(tab.id, { type: "GET_BOARD_STATUS" });
      if (!boardRes || !boardRes.hasButton) {
        setStatusIndicator("dot-board", "lbl-board", "warn", "Not in game");
      } else if (boardRes.active) {
        const camText = boardRes.label ? `Camera ${boardRes.label} (switching...)` : "Camera active";
        setStatusIndicator("dot-board", "lbl-board", "warn", camText);
      } else {
        setStatusIndicator("dot-board", "lbl-board", "ok", "Virtual Board");
      }
    } catch (_) {
      setStatusIndicator("dot-board", "lbl-board", "warn", "Reload tab");
    }
  }

  const serverUrl = document.getElementById("serverUrl").value.trim();
  if (!serverUrl) {
    setStatusIndicator("dot-srv", "lbl-srv", "warn", "No URL set");
    return;
  }

  const srvRes = await chrome.runtime.sendMessage({
    type: "CHECK_SERVER_STATUS",
    serverUrl,
  });
  if (srvRes && srvRes.ok) {
    const adState = (srvRes.status && srvRes.status.autodarts_status) || "Online";
    setStatusIndicator("dot-srv", "lbl-srv", "ok", adState);
  } else {
    setStatusIndicator("dot-srv", "lbl-srv", "err", "Offline");
  }
}

async function saveSettings() {
  await chrome.storage.local.set({
    serverUrl: document.getElementById("serverUrl").value.trim(),
    autoVirtualBoard: document.getElementById("autoVirtualBoard").checked,
  });
}

async function init() {
  const stored = await chrome.storage.local.get({
    serverUrl: "http://localhost:8080",
    autoVirtualBoard: true,
  });
  document.getElementById("serverUrl").value = stored.serverUrl;
  document.getElementById("autoVirtualBoard").checked = stored.autoVirtualBoard;

  document.getElementById("serverUrl").addEventListener("change", async () => {
    await saveSettings();
    refreshPopupStatus();
  });
  document.getElementById("autoVirtualBoard").addEventListener("change", saveSettings);

  document.getElementById("btn-login").addEventListener("click", async () => {
    await saveSettings();
    const serverUrl = document.getElementById("serverUrl").value.trim();
    if (!serverUrl) {
      setFeedback("Enter your LED Server URL first.", "err");
      return;
    }
    setFeedback("Reading refresh token from play.autodarts.com...", "");
    const tokenRes = await readTokenFromAutodartsTab();
    if (!tokenRes.ok) {
      setFeedback(tokenRes.error, "err");
      return;
    }

    setFeedback("Sending token to LED server...", "");
    const sendRes = await chrome.runtime.sendMessage({
      type: "SEND_TOKEN_TO_SERVER",
      serverUrl,
      refreshToken: tokenRes.token,
      clientId: "autodarts-play",
    });
    if (sendRes && sendRes.ok) {
      setFeedback(sendRes.message || "LED server logged in!", "ok");
      setTimeout(refreshPopupStatus, 500);
    } else {
      setFeedback((sendRes && sendRes.error) || "Failed to send token.", "err");
    }
  });

  document.getElementById("btn-switch").addEventListener("click", async () => {
    const tab = await findAutodartsTab();
    if (!tab) {
      setFeedback("Open play.autodarts.com in a tab first.", "err");
      return;
    }
    try {
      const resp = await chrome.tabs.sendMessage(tab.id, { type: "SWITCH_TO_VIRTUAL_NOW" });
      if (resp && resp.ok) {
        setFeedback("Switched to virtual dartboard.", "ok");
        setTimeout(refreshPopupStatus, 300);
      } else {
        setFeedback((resp && resp.error) || "Button not found.", "err");
      }
    } catch (_) {
      setFeedback("Reload the play.autodarts.com tab and try again.", "err");
    }
  });

  document.getElementById("btn-open").addEventListener("click", async () => {
    await saveSettings();
    const baseUrl = normalizeServerUrl(document.getElementById("serverUrl").value);
    if (!baseUrl) {
      setFeedback("Enter your LED Server URL first.", "err");
      return;
    }
    chrome.tabs.create({ url: baseUrl });
  });

  refreshPopupStatus();
}

init();

