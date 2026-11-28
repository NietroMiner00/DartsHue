function normalizeServerUrl(url) {
  let clean = String(url || "").trim().replace(/\/+$/, "");
  if (clean && !/^https?:\/\//i.test(clean)) {
    clean = "http://" + clean;
  }
  return clean;
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || !msg.type) return false;

  if (msg.type === "SEND_TOKEN_TO_SERVER") {
    const baseUrl = normalizeServerUrl(msg.serverUrl);
    if (!baseUrl) {
      sendResponse({ ok: false, error: "Enter your LED Server URL first." });
      return false;
    }
    if (!msg.refreshToken) {
      sendResponse({ ok: false, error: "No refresh token provided." });
      return false;
    }

    const payload = { refresh_token: msg.refreshToken };
    if (msg.clientId) {
      payload.client_id = msg.clientId;
    }

    fetch(`${baseUrl}/api/autodarts/token`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
      .then(async (res) => {
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) {
          throw new Error(data.error || `HTTP ${res.status}`);
        }
        sendResponse({
          ok: true,
          message: data.message || "Refresh token sent to LED server.",
        });
      })
      .catch((err) => {
        sendResponse({ ok: false, error: err.message || "Request failed" });
      });
    return true;
  }

  if (msg.type === "CHECK_SERVER_STATUS") {
    const baseUrl = normalizeServerUrl(msg.serverUrl);
    if (!baseUrl) {
      sendResponse({ ok: false, error: "No server URL configured." });
      return false;
    }

    fetch(`${baseUrl}/api/status`)
      .then(async (res) => {
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          throw new Error(data.error || `HTTP ${res.status}`);
        }
        sendResponse({ ok: true, status: data });
      })
      .catch((err) => {
        sendResponse({ ok: false, error: err.message || "Unreachable" });
      });
    return true;
  }

  return false;
});

