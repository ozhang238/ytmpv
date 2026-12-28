const $ = (selector, root = document) => root.querySelector(selector);

const ICONS = {
  play: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l10.5-6.5L8 5.5Z" fill="currentColor" stroke="none"/></svg>',
  trash: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3m-8 0 1 13h8l1-13"/></svg>',
};

const state = {
  files: [],
  loading: false,
};

function isAndroid() {
  return /Android/i.test(navigator.userAgent);
}

function isIOS() {
  return /iPhone|iPad|iPod/i.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
}

function defaultPlayer() {
  return isAndroid() || isIOS() ? "vlc" : "mpv";
}

function preferredPlayer() {
  try {
    const saved = localStorage.getItem("ytmpv.player");
    if (saved === "vlc" || saved === "mpv") return saved;
  } catch {
    // Ignore storage access errors and use the platform default.
  }
  return defaultPlayer();
}

function playerLabel() {
  return preferredPlayer() === "vlc" ? "VLC" : "mpv";
}

const elements = {
  refreshBtn: $("#refreshDownloadsBtn"),
  meta: $("#downloadsMeta"),
  notice: $("#downloadsNotice"),
  content: $("#downloadsContent"),
  toasts: $("#toasts"),
};

function icon(name) {
  const template = document.createElement("template");
  template.innerHTML = ICONS[name] || "";
  return template.content.firstElementChild;
}

function showToast(message, kind = "") {
  if (!elements.toasts) return;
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

function formatBytes(bytes) {
  if (!bytes && bytes !== 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = Number(bytes);
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value >= 100 || unit === 0 ? value.toFixed(0) : value.toFixed(1)} ${units[unit]}`;
}

function formatModified(epochSeconds) {
  if (!epochSeconds) return "";
  const date = new Date(Number(epochSeconds) * 1000);
  if (Number.isNaN(date.getTime())) return "";
  try {
    return new Intl.DateTimeFormat(undefined, {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(date);
  } catch {
    return date.toLocaleString();
  }
}

function csrfToken() {
  const prefix = "ytmpv_csrf=";
  const entry = document.cookie.split("; ").find((row) => row.startsWith(prefix));
  return entry ? decodeURIComponent(entry.slice(prefix.length)) : "";
}

async function api(path, options = {}) {
  const config = { ...options };
  config.headers = { ...(options.headers || {}) };
  if (config.body) {
    config.headers["Content-Type"] = "application/json";
  }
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
  if (!response.ok) {
    throw new Error((data && data.error) || `Request failed (${response.status})`);
  }
  return data;
}

function protocolPlayerUrl(file) {
  const url = new URL("ytmpv://play");
  url.searchParams.set("path", file.stream_path || file.path);
  if (file.stream_token) url.searchParams.set("token", file.stream_token);
  if (file.name) url.searchParams.set("title", file.name);
  url.searchParams.set("player", preferredPlayer());
  return url.toString();
}

function absoluteStreamUrl(file) {
  const stream = file.stream_url || file.path;
  return new URL(stream, window.location.origin).toString();
}

function vlcMobileUrl(streamUrl, filename = "") {
  const url = new URL(streamUrl);
  if (isIOS()) {
    return `vlc-x-callback://x-callback-url/stream?url=${encodeURIComponent(url.toString())}`;
  }
  const ext = (String(filename).split(".").pop() || "").toLowerCase();
  const audio = ["mp3", "m4a", "opus", "ogg", "flac", "wav"].includes(ext);
  const type = audio ? "audio/*" : "video/*";
  return `intent://${url.host}${url.pathname}${url.search}#Intent;scheme=${url.protocol.replace(":", "")};package=org.videolan.vlc;type=${type};S.browser_fallback_url=${encodeURIComponent(url.toString())};end`;
}

function playerLaunchUrl(file) {
  if (preferredPlayer() === "vlc" && (isAndroid() || isIOS())) {
    const stream = file.stream_url || file.path;
    if (stream) return vlcMobileUrl(absoluteStreamUrl(file), file.name || "");
  }
  return protocolPlayerUrl(file);
}

function launchProtocol(url) {
  const link = document.createElement("a");
  link.href = url;
  link.style.display = "none";
  document.body.append(link);
  link.click();
  link.remove();
}

async function deleteFile(file) {
  const confirmed = window.confirm(`Delete “${file.name}”? This cannot be undone.`);
  if (!confirmed) return;
  try {
    await api("/api/files/delete", {
      method: "POST",
      body: JSON.stringify({ path: file.path || file.stream_path }),
    });
    showToast(`Deleted ${file.name}`, "success");
    await loadFiles();
  } catch (error) {
    showToast(error.message, "error");
  }
}

function createFileRow(file) {
  const row = document.createElement("article");
  row.className = "download-file";

  const main = document.createElement("div");
  main.className = "download-file-main";
  const name = document.createElement("div");
  name.className = "download-file-name";
  name.textContent = file.name;
  name.title = file.relative_path || file.name;
  const meta = document.createElement("div");
  meta.className = "download-file-meta";
  const parts = [];
  if (file.size !== null && file.size !== undefined) parts.push(formatBytes(file.size));
  const modified = formatModified(file.modified);
  if (modified) parts.push(modified);
  meta.textContent = parts.join(" · ");
  main.append(name, meta);

  const actions = document.createElement("div");
  actions.className = "download-file-actions";

  const open = document.createElement("a");
  open.className = "small-button";
  open.href = file.stream_url || file.path;
  open.target = "_blank";
  open.rel = "noopener";
  open.title = "Open the file in a new tab";
  open.textContent = "Open";

  const play = document.createElement("button");
  play.type = "button";
  play.className = "small-button";
  const label = playerLabel();
  play.title = `Play in local ${label} via the ytmpv:// handler`;
  const playIcon = icon("play");
  if (playIcon) play.append(playIcon);
  play.append(document.createTextNode(`Play in ${label}`));
  play.addEventListener("click", () => {
    launchProtocol(playerLaunchUrl(file));
    showToast(`Opening “${file.name}” in ${label}`, "success");
  });

  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "small-button danger";
  remove.title = "Delete this file";
  const trashIcon = icon("trash");
  if (trashIcon) remove.append(trashIcon);
  remove.append(document.createTextNode("Delete"));
  remove.addEventListener("click", () => deleteFile(file));

  actions.append(open, play, remove);
  row.append(main, actions);
  return row;
}

function appendFileGroup(container, title, files) {
  const section = document.createElement("section");
  section.className = "download-group";
  if (title) {
    const heading = document.createElement("h2");
    heading.className = "download-group-title";
    heading.textContent = title;
    section.append(heading);
  }
  const list = document.createElement("div");
  list.className = "download-list";
  for (const file of files) list.append(createFileRow(file));
  section.append(list);
  container.append(section);
}

function emptyState(title, text) {
  const wrapper = document.createElement("section");
  wrapper.className = "empty-state";
  const heading = document.createElement("h2");
  heading.textContent = title;
  const paragraph = document.createElement("p");
  paragraph.textContent = text;
  wrapper.append(heading, paragraph);
  return wrapper;
}

function renderFiles() {
  elements.content.replaceChildren();
  if (!state.files.length) {
    elements.content.append(
      emptyState("No downloads yet", "Downloaded videos and audio will appear here."),
    );
    return;
  }

  const rootFiles = state.files.filter((file) => !file.directory);
  if (rootFiles.length) appendFileGroup(elements.content, "", rootFiles);

  const groups = new Map();
  for (const file of state.files) {
    if (!file.directory) continue;
    if (!groups.has(file.directory)) groups.set(file.directory, []);
    groups.get(file.directory).push(file);
  }
  for (const [directory, files] of [...groups.entries()].sort((a, b) =>
    a[0].localeCompare(b[0], undefined, { sensitivity: "base" }),
  )) {
    appendFileGroup(elements.content, directory, files);
  }
}

async function loadFiles() {
  if (state.loading) return;
  state.loading = true;
  elements.refreshBtn.disabled = true;
  elements.refreshBtn.classList.add("is-spinning");
  try {
    const data = await api("/api/files");
    state.files = Array.isArray(data.files) ? data.files : [];
    const count = state.files.length;
    elements.meta.textContent = `${count} file${count === 1 ? "" : "s"} · ${formatBytes(
      data.total_size || 0,
    )}`;
    setNotice(null);
    renderFiles();
  } catch (error) {
    elements.meta.textContent = "Unavailable";
    setNotice(`Could not load downloads: ${error.message}`);
    elements.content.replaceChildren();
    showToast(error.message, "error");
  } finally {
    state.loading = false;
    elements.refreshBtn.disabled = false;
    elements.refreshBtn.classList.remove("is-spinning");
  }
}

elements.refreshBtn.addEventListener("click", loadFiles);
loadFiles();
