const $ = (selector, root = document) => root.querySelector(selector);

const elements = {
  user: $("#settingsUser"),
  notice: $("#settingsNotice"),
  cookieStatus: $("#cookieStatus"),
  cookieFile: $("#cookieFile"),
  uploadCookies: $("#uploadCookiesBtn"),
  removeCookies: $("#removeCookiesBtn"),
  adminCard: $("#adminCard"),
  playerSelect: $("#playerSelect"),
  logout: $("#logoutBtn"),
  toasts: $("#toasts"),
};

function defaultPlayer() {
  const mobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  return mobile ? "vlc" : "mpv";
}

function storedPlayer() {
  try {
    const saved = localStorage.getItem("ytmpv.player");
    if (saved === "vlc" || saved === "mpv") return saved;
  } catch {
    // Ignore storage access errors and use the platform default.
  }
  return defaultPlayer();
}

elements.playerSelect.value = storedPlayer();
elements.playerSelect.addEventListener("change", () => {
  const player = elements.playerSelect.value === "vlc" ? "vlc" : "mpv";
  try {
    localStorage.setItem("ytmpv.player", player);
  } catch {
    // Ignore browser storage failures; the page still works with the default.
  }
  showToast(`Player set to ${player === "vlc" ? "VLC" : "mpv"}`, "success");
});

function csrfToken() {
  const prefix = "ytmpv_csrf=";
  const entry = document.cookie.split("; ").find((row) => row.startsWith(prefix));
  return entry ? decodeURIComponent(entry.slice(prefix.length)) : "";
}

async function api(path, options = {}) {
  const config = { ...options };
  config.headers = { ...(options.headers || {}) };
  if (config.body) config.headers["Content-Type"] = "application/json";
  const method = (config.method || "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const token = csrfToken();
    if (token) config.headers["X-CSRF-Token"] = token;
  }
  const response = await fetch(path, config);
  if (response.status === 401) {
    window.location.href = "/login";
    throw new Error("Authentication required");
  }
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (!response.ok) throw new Error((data && data.error) || `Request failed (${response.status})`);
  return data;
}

function showToast(message, kind = "") {
  const toast = document.createElement("div");
  toast.className = `toast${kind ? ` is-${kind}` : ""}`;
  toast.textContent = message;
  elements.toasts.append(toast);
  window.setTimeout(() => {
    toast.style.opacity = "0";
    toast.style.transform = "translateY(5px)";
    window.setTimeout(() => toast.remove(), 220);
  }, 4200);
}

function setNotice(message) {
  elements.notice.replaceChildren();
  if (!message) {
    elements.notice.hidden = true;
    return;
  }
  elements.notice.hidden = false;
  elements.notice.textContent = message;
}

function renderAuth(auth) {
  elements.cookieStatus.textContent = auth.configured
    ? auth.label
    : "No cookie file configured for this account.";
}

async function loadMe() {
  try {
    const data = await api("/api/me");
    const user = data.user;
    elements.user.textContent = `${user.username}${user.is_admin ? " · admin" : ""}`;
    elements.adminCard.hidden = !user.is_admin;
    renderAuth(data.auth);
    setNotice(null);
  } catch (error) {
    elements.user.textContent = "Unavailable";
    setNotice(`Could not load account settings: ${error.message}`);
    showToast(error.message, "error");
  }
}

elements.uploadCookies.addEventListener("click", async () => {
  const file = elements.cookieFile.files?.[0];
  if (!file) {
    showToast("Choose a cookies.txt file first", "error");
    return;
  }
  elements.uploadCookies.disabled = true;
  try {
    const text = await file.text();
    const data = await api("/api/me/cookies", {
      method: "POST",
      body: JSON.stringify({ cookies: text }),
    });
    renderAuth(data.auth);
    elements.cookieFile.value = "";
    showToast("Cookies updated", "success");
  } catch (error) {
    showToast(error.message, "error");
  } finally {
    elements.uploadCookies.disabled = false;
  }
});

elements.removeCookies.addEventListener("click", async () => {
  if (!window.confirm("Remove your YouTube cookies? Feeds and personalized results will stop working until you upload new ones.")) {
    return;
  }
  elements.removeCookies.disabled = true;
  try {
    const data = await api("/api/me/cookies", { method: "DELETE" });
    renderAuth(data.auth);
    showToast("Cookies removed", "success");
  } catch (error) {
    showToast(error.message, "error");
  } finally {
    elements.removeCookies.disabled = false;
  }
});

elements.logout.addEventListener("click", async () => {
  elements.logout.disabled = true;
  try {
    await api("/api/auth/logout", { method: "POST", body: "{}" });
    window.location.replace("/login");
  } catch (error) {
    showToast(error.message, "error");
    elements.logout.disabled = false;
  }
});

loadMe();
