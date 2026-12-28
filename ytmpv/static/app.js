const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const ICONS = {
  play: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l10.5-6.5L8 5.5Z" fill="currentColor" stroke="none"/></svg>',
  download: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v12m0 0 4-4m-4 4-4-4M5 21h14"/></svg>',
  cancel: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg>',
  search: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
  comments: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12a8 8 0 0 1-8 8H8l-4 3v-6.2A8 8 0 1 1 21 12Z"/></svg>',
  browser: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m10 9 5 3-5 3V9Z"/></svg>',
};

const STORAGE = {
  sort: "ytmpv.sort",
  group: "ytmpv.group",
  quality: "ytmpv.quality",
  player: "ytmpv.player",
};

function stored(key, fallback) {
  try {
    return localStorage.getItem(key) || fallback;
  } catch {
    return fallback;
  }
}

function store(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {
    return;
  }
}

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
  return state.player === "vlc" || state.player === "mpv" ? state.player : defaultPlayer();
}

function playerLabel() {
  return preferredPlayer() === "vlc" ? "VLC" : "mpv";
}

const state = {
  feed: "home",
  videos: [],
  feedData: null,
  status: null,
  jobs: [],
  query: "",
  searchQuery: "",
  channelId: "",
  channelName: "",
  channelOptions: [],
  subscriptionsLoaded: false,
  subscriptionsLoading: false,
  channelPlaylists: [],
  playlistsLoading: false,
  playlistsCollapsed: false,
  sort: stored(STORAGE.sort, "feed"),
  group: stored(STORAGE.group, "none"),
  quality: stored(STORAGE.quality, "best"),
  player: stored(STORAGE.player, defaultPlayer()),
  loading: false,
  loadingMore: false,
  feedRequest: 0,
  nextOffset: 0,
  hasMore: false,
  pageSize: 50,
  jobsBusy: false,
};

const elements = {
  feedTabs: $$(".feed-tab"),
  refreshBtn: $("#refreshBtn"),
  downloadsBtn: $("#downloadsBtn"),
  authBadge: $("#authBadge"),
  authLabel: $("#authLabel"),
  notice: $("#notice"),
  searchInput: $("#searchInput"),
  searchBtn: $("#searchBtn"),
  sortSelect: $("#sortSelect"),
  channelSelect: $("#channelSelect"),
  qualitySelect: $("#qualitySelect"),
  feedMeta: $("#feedMeta"),
  feedContent: $("#feedContent"),
  feedMore: $("#feedMore"),
  channelLayout: $("#channelLayout"),
  channelFeed: $("#channelFeed"),
  playlistsPanel: $("#playlistsPanel"),
  playlistsList: $("#playlistsList"),
  playlistsSummary: $("#playlistsSummary"),
  playlistsToggle: $("#playlistsToggle"),
  playlistsBody: $("#playlistsBody"),
  loadMoreBtn: $("#loadMoreBtn"),
  loadMoreLabel: $("#loadMoreLabel"),
  jobsPanel: $("#jobsPanel"),
  jobsList: $("#jobsList"),
  jobsEmpty: $("#jobsEmpty"),
  jobsSubtitle: $("#jobsSubtitle"),
  jobCount: $("#jobCount"),
  closeJobsBtn: $("#closeJobsBtn"),
  clearJobsBtn: $("#clearJobsBtn"),
  scrim: $("#scrim"),
  toasts: $("#toasts"),
  browserPlayer: $("#browserPlayer"),
  browserPlayerTitle: $("#browserPlayerTitle"),
  browserFrame: $("#browserFrame"),
  closePlayerBtn: $("#closePlayerBtn"),
};

let browserTrigger = null;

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

function icon(name) {
  const template = document.createElement("template");
  template.innerHTML = ICONS[name] || "";
  return template.content.firstElementChild;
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

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined) return "";
  const total = Math.max(0, Math.floor(Number(seconds)));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${minutes}:${String(secs).padStart(2, "0")}`;
}

function formatBytes(bytes) {
  if (!bytes && bytes !== 0) return "";
  const units = ["B", "KB", "MB", "GB"];
  let value = Number(bytes);
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${value >= 100 ? value.toFixed(0) : value.toFixed(1)} ${units[unit]}`;
}

function formatViews(count) {
  if (count === null || count === undefined || count === "") return "";
  const n = Number(count);
  if (!Number.isFinite(n)) return "";
  try {
    return new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(n) + " views";
  } catch {
    return `${n} views`;
  }
}

function formatPublished(ts) {
  if (!ts) return "";
  const d = new Date(Number(ts) * 1000);
  if (Number.isNaN(d.getTime())) return "";
  try {
    return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", year: "numeric" }).format(d);
  } catch {
    return d.toLocaleDateString();
  }
}

function formatEta(seconds) {
  if (seconds === null || seconds === undefined) return "";
  const total = Math.max(0, Math.floor(Number(seconds)));
  const minutes = Math.floor(total / 60);
  const secs = total % 60;
  return `${minutes}:${String(secs).padStart(2, "0")}`;
}

function hashHue(text) {
  let hash = 0;
  for (let index = 0; index < text.length; index += 1) {
    hash = (hash * 31 + text.charCodeAt(index)) >>> 0;
  }
  return hash % 360;
}

function channelAvatar(name) {
  const avatar = document.createElement("span");
  avatar.className = "channel-avatar";
  avatar.style.setProperty("--avatar-hue", String(hashHue(name || "YouTube")));
  avatar.textContent = (name || "Y").trim().charAt(0).toUpperCase();
  avatar.setAttribute("aria-hidden", "true");
  return avatar;
}

function setNotice(message, kind = "") {
  elements.notice.replaceChildren();
  if (!message) {
    elements.notice.hidden = true;
    return;
  }
  elements.notice.hidden = false;
  elements.notice.className = `notice${kind ? ` is-${kind}` : ""}`;
  const strong = document.createElement("strong");
  strong.textContent = message.title;
  const text = document.createElement("span");
  text.textContent = ` ${message.text}`;
  elements.notice.append(strong, text);
  if (message.command) {
    const code = document.createElement("code");
    code.textContent = message.command;
    elements.notice.append(document.createElement("br"), code);
  }
}

function updateNotice() {
  if (state.feedData?.warning) {
    const noAuth = state.feedData.auth && state.feedData.auth.configured === false;
    setNotice({
      title: "Feed unavailable.",
      text: state.feedData.warning,
      command: noAuth
        ? "python3 -m ytmpv --cookies ~/.config/ytmpv/cookies.txt"
        : "",
    });
    return;
  }
  setNotice(null);
}

async function loadStatus() {
  try {
    const status = await api("/api/status");
    state.status = status;
    const configured = status.auth.configured;
    elements.authBadge.className = `auth-badge ${configured ? "is-ok" : "is-warn"}`;
    elements.authLabel.textContent = status.auth.label;
    elements.authBadge.title = `${status.auth.label} · ${status.yt_dlp.version || "yt-dlp"}`;
    updateNotice();
  } catch (error) {
    elements.authBadge.className = "auth-badge is-warn";
    elements.authLabel.textContent = "Status unavailable";
    showToast(error.message, "error");
  }
}

function renderSkeletons() {
  elements.feedContent.innerHTML = "";
  const grid = document.createElement("div");
  grid.className = "skeleton-grid";
  for (let index = 0; index < 12; index += 1) {
    const card = document.createElement("div");
    card.className = "skeleton-card";
    const thumb = document.createElement("div");
    thumb.className = "skeleton-thumb";
    const line = document.createElement("div");
    line.className = "skeleton-line";
    const shortLine = document.createElement("div");
    shortLine.className = "skeleton-line short";
    card.append(thumb, line, shortLine);
    grid.append(card);
  }
  elements.feedContent.append(grid);
}

function sortedVideos(videos) {
  const sorted = [...videos];
  const byTitle = (a, b) => a.title.localeCompare(b.title, undefined, { sensitivity: "base" });
  const byChannel = (a, b) =>
    a.channel.localeCompare(b.channel, undefined, { sensitivity: "base" }) || byTitle(a, b);
  switch (state.sort) {
    case "title":
      sorted.sort(byTitle);
      break;
    case "channel":
      sorted.sort(byChannel);
      break;
    case "duration-desc":
      sorted.sort((a, b) => (b.duration || -1) - (a.duration || -1));
      break;
    case "duration-asc":
      sorted.sort((a, b) => {
        if (a.duration === null) return 1;
        if (b.duration === null) return -1;
        return a.duration - b.duration;
      });
      break;
    case "last-added":
      sorted.sort((a, b) => {
        if (state.feed === "watch_later") return a.feed_index - b.feed_index;
        if (a.timestamp && b.timestamp) return b.timestamp - a.timestamp;
        if (a.timestamp) return -1;
        if (b.timestamp) return 1;
        return a.feed_index - b.feed_index;
      });
      break;
    default:
      sorted.sort((a, b) => a.feed_index - b.feed_index);
      break;
  }
  return sorted;
}

function createButton(label, iconName, action, primary = false) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = `action${primary ? " primary" : ""}`;
  button.dataset.action = action;
  if (iconName) {
    const glyph = icon(iconName);
    if (glyph) button.append(glyph);
  }
  const text = document.createElement("span");
  text.textContent = label;
  button.append(text);
  return button;
}

function createCard(video, index) {
  const card = document.createElement("article");
  card.className = "card";
  card.dataset.id = video.id;
  card.style.animationDelay = `${Math.min(index * 7, 180)}ms`;

  const thumb = document.createElement("div");
  thumb.className = "thumb";

  const image = document.createElement("img");
  image.src = video.thumbnail;
  image.alt = "";
  image.loading = "lazy";
  image.decoding = "async";
  image.referrerPolicy = "no-referrer";
  image.addEventListener(
    "error",
    () => {
      image.remove();
    },
    { once: true },
  );

  const shade = document.createElement("span");
  shade.className = "thumb-shade";

  const hit = document.createElement("button");
  hit.type = "button";
  hit.className = "thumb-hit";
  hit.dataset.action = "browser";
  hit.setAttribute("aria-label", `Play ${video.title} in browser`);

  const isLive = video.live_status === "is_live";
  const duration = document.createElement("span");
  duration.className = `duration-badge${isLive ? " is-hidden" : ""}`;
  duration.textContent = formatDuration(video.duration);

  const actions = document.createElement("div");
  actions.className = "thumb-actions";
  const watchButton = createButton("Watch", "play", "browser", true);
  watchButton.title = "Watch in browser";
  actions.append(
    watchButton,
    createButton("Download", "download", "download"),
    createButton("Comments", "comments", "comments"),
  );

  thumb.append(image, shade, hit);
  if (isLive) {
    const live = document.createElement("span");
    live.className = "live-badge";
    live.textContent = "Live";
    thumb.append(live);
  }
  if (duration.textContent) {
    thumb.append(duration);
  }
  thumb.append(actions);

  const body = document.createElement("div");
  body.className = "card-body";

  const title = document.createElement("h3");
  title.className = "card-title";
  title.textContent = video.title;

  const channelRow = document.createElement("div");
  channelRow.className = "channel-row";
  const channel = document.createElement("button");
  channel.type = "button";
  channel.className = "channel-name channel-link";
  channel.textContent = video.channel || "YouTube";
  channel.title = "View this channel";
  if (video.channel_id) {
    channel.dataset.channelId = video.channel_id;
    channel.dataset.channelName = video.channel || "";
  }
  channelRow.append(channelAvatar(video.channel || "YouTube"), channel);

  const meta = document.createElement("div");
  meta.className = "video-meta";
  const parts = [];
  const pub = formatPublished(video.timestamp);
  if (pub) parts.push(pub);
  if (duration.textContent) parts.push(duration.textContent);
  if (isLive) parts.push("Live now");
  if (!parts.length) parts.push("YouTube");
  meta.textContent = parts.join(" · ");

  body.append(title, channelRow, meta);
  card.append(thumb, body);
  return card;
}

function emptyState(title, text, command = "", iconName = "play") {
  const wrapper = document.createElement("section");
  wrapper.className = "empty-state";
  const iconBox = document.createElement("span");
  iconBox.className = "empty-icon";
  const glyph = icon(iconName);
  if (glyph) iconBox.append(glyph);
  const heading = document.createElement("h2");
  heading.textContent = title;
  const paragraph = document.createElement("p");
  paragraph.textContent = text;
  wrapper.append(iconBox, heading, paragraph);
  if (command) {
    const code = document.createElement("code");
    code.textContent = command;
    wrapper.append(code);
  }
  return wrapper;
}

function matchesFilter(video) {
  const query = state.query.trim().toLowerCase();
  if (!query) return true;
  return (
    video.title.toLowerCase().includes(query) ||
    video.channel.toLowerCase().includes(query)
  );
}

function collectChannelOptions(videos) {
  const options = new Map();
  for (const video of videos) {
    if (video.channel_id && video.channel) options.set(video.channel_id, video.channel);
  }
  return [...options.entries()]
    .map(([id, name]) => ({ id, name }))
    .sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }));
}

function mergeChannelOptions(options) {
  const merged = new Map(state.channelOptions.map((option) => [option.id, option.name]));
  for (const option of options) merged.set(option.id, option.name);
  state.channelOptions = [...merged.entries()]
    .map(([id, name]) => ({ id, name }))
    .sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }));
}

function renderChannelSelect() {
  elements.channelSelect.replaceChildren();
  const all = document.createElement("option");
  all.value = "";
  all.textContent = "All channels";
  elements.channelSelect.append(all);
  for (const channel of state.channelOptions) {
    const option = document.createElement("option");
    option.value = channel.id;
    option.textContent = channel.name;
    elements.channelSelect.append(option);
  }
  elements.channelSelect.value = state.channelId;
  elements.channelSelect.disabled = false;
}

function resetChannelOptions() {
  if (!state.subscriptionsLoaded) state.channelOptions = [];
  renderChannelSelect();
}

function renderFeed() {
  if (!state.feedData) return;
  elements.feedContent.replaceChildren();
  const filtered = state.videos.filter(matchesFilter);
  const sorted = sortedVideos(filtered);

  if (!sorted.length) {
    if (state.videos.length === 0 && state.feed === "search") {
      elements.feedContent.append(
        emptyState(
          "No results",
          `Nothing on YouTube matched “${state.feedData.query}”.`,
          "",
          "search",
        ),
      );
    } else if (state.videos.length === 0 && state.channelId) {
      elements.feedContent.append(
        emptyState(
          "No videos",
          `Nothing came back from “${state.channelName || "this channel"}”.`,
        ),
      );
    } else if (state.videos.length === 0) {
      const configured = state.feedData.auth?.configured;
      const command = configured
        ? ""
        : "python3 -m ytmpv --cookies ~/.config/ytmpv/cookies.txt";
      const text = configured
        ? `No videos came back. Sign in to YouTube in ${state.feedData.auth.label}, then refresh.`
        : "Give ytmpv a logged-in YouTube session to load your personal feed.";
      elements.feedContent.append(emptyState("Nothing to show yet", text, command));
    } else {
      const details = [];
      if (state.channelId) details.push(`from “${state.channelName || "this channel"}”`);
      if (state.query.trim()) details.push(`matching “${state.query.trim()}”`);
      elements.feedContent.append(
        emptyState("No matches", `Nothing ${details.join(" and ")}.`),
      );
    }
    return;
  }

  if (state.group === "channel") {
    const groups = new Map();
    for (const video of sorted) {
      if (!groups.has(video.channel)) groups.set(video.channel, []);
      groups.get(video.channel).push(video);
    }
    const ordered = [...groups.entries()].sort((a, b) =>
      a[0].localeCompare(b[0], undefined, { sensitivity: "base" }),
    );
    let runningIndex = 0;
    for (const [channel, videos] of ordered) {
      const section = document.createElement("section");
      section.className = "channel-group";
      const heading = document.createElement("h2");
      heading.className = "channel-heading";
      heading.append(channelAvatar(channel));
      const name = document.createElement("span");
      name.textContent = channel;
      const count = document.createElement("span");
      count.className = "channel-count";
      count.textContent = `${videos.length} video${videos.length === 1 ? "" : "s"}`;
      heading.append(name, count);
      const grid = document.createElement("div");
      grid.className = "feed-grid";
      for (const video of videos) {
        grid.append(createCard(video, runningIndex));
        runningIndex += 1;
      }
      section.append(heading, grid);
      elements.feedContent.append(section);
    }
  } else {
    const grid = document.createElement("div");
    grid.className = "feed-grid";
    sorted.forEach((video, index) => grid.append(createCard(video, index)));
    elements.feedContent.append(grid);
  }
}

function renderFeedMeta() {
  if (!state.feedData) {
    elements.feedMeta.textContent = "";
    return;
  }
  const total = state.videos.length;
  const query = state.query.trim();
  const visible = query ? state.videos.filter(matchesFilter).length : total;
  const time = new Date(state.feedData.fetched_at * 1000).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
  });
  const plus = state.hasMore ? "+" : "";
  const count = query ? `${visible} of ${total}${plus}` : `${total}${plus}`;
  const source = state.channelId
    ? ` from “${state.channelName || "channel"}”`
    : "";
  const cached = state.feedData.from_cache ? " · cached" : "";
  if (state.feed === "search") {
    elements.feedMeta.textContent = `${count} result${total === 1 ? "" : "s"} for “${
      state.feedData.query
    }” · updated ${time}${cached}`;
    return;
  }
  const newest =
    state.feed === "watch_later" && ["feed", "last-added"].includes(state.sort)
      ? " · newest first"
      : "";
  elements.feedMeta.textContent = `${count} video${total === 1 ? "" : "s"}${source} · updated ${time}${cached}${newest}`;
}

function renderLoadMore() {
  if (!elements.feedMore) return;
  const visible = Boolean(state.feedData && state.hasMore);
  elements.feedMore.hidden = !visible;
  if (!visible) return;
  elements.loadMoreLabel.textContent = `${state.videos.length} loaded`;
  elements.loadMoreBtn.disabled = state.loadingMore;
  elements.loadMoreBtn.textContent = state.loadingMore ? "Loading…" : "Load more";
}

function updateSearchUi() {
  const searching = state.feed === "search";
  elements.searchInput.placeholder = searching
    ? "Filter results or search YouTube again"
    : "Filter titles or search YouTube";
}

function renderSearchPrompt(focus = false) {
  elements.feedContent.replaceChildren(
    emptyState(
      "Search YouTube",
      "Type a query in the search box and press Enter to search all of YouTube.",
      "",
      "search",
    ),
  );
  elements.feedMeta.textContent = "";
  if (focus) elements.searchInput.focus();
}

function setPlaylistsCollapsed(collapsed) {
  state.playlistsCollapsed = Boolean(collapsed);
  if (!elements.playlistsPanel) return;
  elements.playlistsPanel.classList.toggle("is-collapsed", state.playlistsCollapsed);
  if (elements.playlistsToggle) {
    elements.playlistsToggle.setAttribute("aria-expanded", String(!state.playlistsCollapsed));
    elements.playlistsToggle.title = state.playlistsCollapsed ? "Expand playlists" : "Collapse playlists";
  }
}

function renderPlaylists() {
  const panel = elements.playlistsPanel;
  const list = elements.playlistsList;
  const layout = elements.channelLayout;
  if (!panel || !list) return;
  const inChannelView = Boolean(state.channelId);
  if (layout) layout.classList.toggle("has-channel-pane", inChannelView);
  panel.hidden = !inChannelView;
  if (!inChannelView) {
    list.replaceChildren();
    return;
  }
  if (elements.playlistsSummary) {
    elements.playlistsSummary.textContent = "Playlists";
    elements.playlistsSummary.title = state.channelName || "Channel playlists";
  }
  setPlaylistsCollapsed(state.playlistsCollapsed);
  list.replaceChildren();
  if (state.playlistsLoading) {
    const empty = document.createElement("div");
    empty.className = "playlists-empty";
    empty.textContent = "Loading playlists…";
    list.append(empty);
    return;
  }
  if (!state.channelPlaylists.length) {
    const empty = document.createElement("div");
    empty.className = "playlists-empty";
    empty.textContent = "No playlists found for this channel.";
    list.append(empty);
    return;
  }
  for (const pl of state.channelPlaylists) {
    const item = document.createElement("article");
    item.className = "playlist-item";
    const info = document.createElement("div");
    info.className = "playlist-info";
    const title = document.createElement("a");
    title.className = "playlist-title";
    title.href = `/playlist?list=${encodeURIComponent(pl.id)}`;
    title.textContent = pl.title || "Untitled playlist";
    const meta = document.createElement("div");
    meta.className = "playlist-meta";
    meta.textContent = pl.count ? `${pl.count} videos` : "Playlist";
    info.append(title, meta);
    const actions = document.createElement("div");
    actions.className = "playlist-actions";
    const view = document.createElement("a");
    view.className = "small-button";
    view.href = `/playlist?list=${encodeURIComponent(pl.id)}`;
    view.textContent = "Open";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "small-button";
    btn.dataset.playlistAction = "download";
    btn.dataset.playlistId = pl.id;
    btn.dataset.playlistTitle = pl.title || "Playlist";
    btn.title = "Download playlist";
    btn.append(icon("download"));
    actions.append(view, btn);
    item.append(info, actions);
    list.append(item);
  }
}

async function loadSubscriptions(refresh = false) {
  if (state.subscriptionsLoading) return;
  state.subscriptionsLoading = true;
  try {
    const data = await api(`/api/subscriptions${refresh ? "?refresh=1" : ""}`);
    const channels = Array.isArray(data.channels)
      ? data.channels
          .filter((channel) => channel && channel.id && channel.name)
          .map((channel) => ({ id: channel.id, name: channel.name }))
      : [];
    if (!channels.length) return;
    const merged = new Map(channels.map((channel) => [channel.id, channel.name]));
    if (state.channelId && state.channelName) {
      merged.set(state.channelId, state.channelName);
    }
    state.channelOptions = [...merged.entries()]
      .map(([id, name]) => ({ id, name }))
      .sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }));
    state.subscriptionsLoaded = true;
    renderChannelSelect();
  } catch (error) {
    if (!state.subscriptionsLoaded) {
      console.warn("Could not load subscriptions:", error.message);
    }
  } finally {
    state.subscriptionsLoading = false;
  }
}

async function loadChannelPlaylists() {
  if (!state.channelId || state.playlistsLoading) return;
  state.playlistsLoading = true;
  renderPlaylists();
  try {
    const data = await api(`/api/channel/playlists?channel_id=${encodeURIComponent(state.channelId)}`);
    state.channelPlaylists = Array.isArray(data.playlists) ? data.playlists : [];
  } catch (error) {
    state.channelPlaylists = [];
    showToast(error.message, "error");
  } finally {
    state.playlistsLoading = false;
    renderPlaylists();
  }
}

async function loadFeed(refresh = false, append = false) {
  if (state.feed === "search" && !state.searchQuery) {
    renderSearchPrompt(true);
    return;
  }
  if (state.loading || state.loadingMore) return;
  const requestId = ++state.feedRequest;
  const offset = append ? state.nextOffset : 0;
  if (append) {
    state.loadingMore = true;
    renderLoadMore();
  } else {
    state.loading = true;
    elements.refreshBtn.classList.add("is-spinning");
    elements.refreshBtn.disabled = true;
    renderSkeletons();
  }
  try {
    const params = new URLSearchParams({
      feed: state.feed,
      refresh: refresh ? "1" : "0",
      limit: String(state.pageSize || 50),
    });
    if (state.feed === "search") params.set("q", state.searchQuery);
    if (state.channelId) params.set("channel_id", state.channelId);
    if (offset) params.set("offset", String(offset));
    const data = await api(`/api/feed?${params.toString()}`);
    if (requestId !== state.feedRequest) return;

    if (append) {
      const known = new Set(state.videos.map((video) => video.id));
      const added = data.videos.filter((video) => !known.has(video.id));
      state.videos = state.videos.concat(added);
    } else {
      state.videos = data.videos;
    }
    state.pageSize = Number(data.limit) || state.pageSize || 50;
    state.nextOffset = Number.isFinite(data.next_offset)
      ? data.next_offset
      : offset + state.pageSize;
    state.hasMore = Boolean(data.has_more);
    state.feedData = append ? { ...state.feedData, ...data, videos: state.videos } : data;

    if (state.channelId) {
      mergeChannelOptions(collectChannelOptions(state.videos));
      const current = state.videos.find((video) => video.channel_id === state.channelId);
      if (current?.channel) state.channelName = current.channel;
      if (!state.channelPlaylists.length && !state.playlistsLoading) {
        loadChannelPlaylists();
      }
    } else if (!state.subscriptionsLoaded) {
      state.channelOptions = collectChannelOptions(state.videos);
    }
    renderChannelSelect();
    updateNotice();
    renderFeed();
    renderFeedMeta();
  } catch (error) {
    if (requestId !== state.feedRequest) return;
    if (append) {
      showToast(error.message, "error");
    } else {
      state.feedData = null;
      state.videos = [];
      state.nextOffset = 0;
      state.hasMore = false;
      if (!state.channelId) resetChannelOptions();
      elements.feedContent.replaceChildren(
        emptyState("Could not load the feed", error.message),
      );
      elements.feedMeta.textContent = "";
      setNotice({ title: "Feed error.", text: error.message }, "error");
    }
  } finally {
    if (requestId === state.feedRequest) {
      state.loading = false;
      state.loadingMore = false;
      elements.refreshBtn.classList.remove("is-spinning");
      elements.refreshBtn.disabled = false;
      renderLoadMore();
    }
  }
}

function selectFeedTab(feed) {
  for (const tab of elements.feedTabs) {
    const active = tab.dataset.feed === feed;
    tab.classList.toggle("is-active", active);
    tab.setAttribute("aria-selected", String(active));
  }
}

function openChannelPage(channelId, channelName) {
  if (!channelId) return;
  state.channelId = channelId;
  state.channelName = channelName || "";
  state.feedData = null;
  state.videos = [];
  state.nextOffset = 0;
  state.hasMore = false;
  state.loading = false;
  state.loadingMore = false;
  state.feedRequest += 1;
  state.channelPlaylists = [];
  state.playlistsLoading = false;
  state.feed = "subscriptions";
  selectFeedTab("subscriptions");
  updateSearchUi();
  mergeChannelOptions([{ id: channelId, name: channelName || channelId }]);
  renderChannelSelect();
  renderLoadMore();
  renderPlaylists();
  loadChannelPlaylists();
  loadFeed();
}

function setFeed(feed) {
  if (state.feed === feed) {
    if (feed === "search") loadFeed();
    return;
  }
  state.feed = feed;
  state.feedData = null;
  state.videos = [];
  state.channelId = "";
  state.channelName = "";
  state.nextOffset = 0;
  state.hasMore = false;
  state.loading = false;
  state.loadingMore = false;
  state.feedRequest += 1;
  state.channelPlaylists = [];
  state.playlistsLoading = false;
  resetChannelOptions();
  renderPlaylists();
  renderLoadMore();
  selectFeedTab(feed);
  updateSearchUi();
  updateNotice();
  if (feed === "search" && !state.searchQuery) {
    renderSearchPrompt(true);
    return;
  }
  loadFeed();
}

function runSearch() {
  const query = elements.searchInput.value.trim();
  if (!query) {
    elements.searchInput.focus();
    showToast("Type a query to search YouTube", "error");
    return;
  }
  state.searchQuery = query;
  state.query = "";
  state.feedData = null;
  state.videos = [];
  state.channelId = "";
  state.channelName = "";
  state.nextOffset = 0;
  state.hasMore = false;
  state.loading = false;
  state.loadingMore = false;
  state.feedRequest += 1;
  resetChannelOptions();
  renderLoadMore();
  elements.searchInput.value = "";
  if (state.feed !== "search") state.feed = "search";
  selectFeedTab("search");
  updateSearchUi();
  updateNotice();
  loadFeed();
}

function openComments(video) {
  const url = new URL("/comments", window.location.origin);
  url.searchParams.set("video_id", video.id);
  window.location.assign(url.toString());
}

function openBrowserPlayer(video, trigger) {
  if (!video) return;
  browserTrigger = trigger || null;
  const embed = new URL(
    `https://www.youtube.com/embed/${encodeURIComponent(video.id)}`,
  );
  embed.searchParams.set("autoplay", "1");
  embed.searchParams.set("rel", "0");
  elements.browserPlayerTitle.textContent = video.title;
  elements.browserFrame.src = embed.toString();
  elements.browserPlayer.hidden = false;
  document.body.style.overflow = "hidden";
  elements.closePlayerBtn.focus();
}

function closeBrowserPlayer() {
  if (elements.browserPlayer.hidden) return;
  elements.browserPlayer.hidden = true;
  elements.browserFrame.removeAttribute("src");
  document.body.style.overflow = "";
  if (browserTrigger) browserTrigger.focus();
  browserTrigger = null;
}

async function downloadVideo(video) {
  try {
    const job = await api("/api/download", {
      method: "POST",
      body: JSON.stringify({
        video_id: video.id,
        title: video.title,
        channel: video.channel,
        thumbnail: video.thumbnail,
        quality: state.quality,
      }),
    });
    openDrawer();
    showToast(
      state.quality === "audio" ? "Audio download started" : "Download started",
      "success",
    );
    await loadJobs();
    return job;
  } catch (error) {
    showToast(error.message, "error");
    return null;
  }
}

function openDrawer() {
  elements.jobsPanel.classList.add("is-open");
  elements.jobsPanel.setAttribute("aria-hidden", "false");
  elements.downloadsBtn.setAttribute("aria-expanded", "true");
  elements.scrim.hidden = false;
  document.body.style.overflow = "hidden";
  loadJobs();
}

function closeDrawer() {
  elements.jobsPanel.classList.remove("is-open");
  elements.jobsPanel.setAttribute("aria-hidden", "true");
  elements.downloadsBtn.setAttribute("aria-expanded", "false");
  elements.scrim.hidden = true;
  document.body.style.overflow = "";
}

function statusLabel(status) {
  switch (status) {
    case "queued":
      return "Queued";
    case "downloading":
      return "Downloading";
    case "processing":
      return "Processing";
    case "completed":
      return "Done";
    case "failed":
      return "Failed";
    case "cancelled":
      return "Cancelled";
    default:
      return status;
  }
}

function jobStatusClass(status) {
  if (status === "completed") return "is-done";
  if (status === "failed" || status === "cancelled") return "is-error";
  if (status === "downloading" || status === "processing") return "is-active";
  return "";
}

function absoluteStreamUrl(job) {
  if (!job || (!job.stream_url && !job.stream_path)) return "";
  return new URL(job.stream_url || job.stream_path, window.location.origin).toString();
}

function protocolPlayerUrl(job) {
  const url = new URL("ytmpv://play");
  url.searchParams.set("path", job.stream_path);
  if (job.stream_token) url.searchParams.set("token", job.stream_token);
  if (job.title) url.searchParams.set("title", job.title);
  url.searchParams.set("player", preferredPlayer());
  return url.toString();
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

function playerLaunchUrl(job) {
  if (preferredPlayer() === "vlc" && (isAndroid() || isIOS())) {
    const stream = job.stream_url || job.stream_path;
    if (stream) return vlcMobileUrl(absoluteStreamUrl(job), job.filename || job.title || "");
  }
  return protocolPlayerUrl(job);
}

async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.append(area);
  area.select();
  const copied = document.execCommand("copy");
  area.remove();
  if (!copied) throw new Error("Could not copy URL");
}

function launchProtocol(url) {
  const link = document.createElement("a");
  link.href = url;
  link.style.display = "none";
  document.body.append(link);
  link.click();
  link.remove();
}

function createJob(job) {
  const item = document.createElement("article");
  item.className = "job";
  item.dataset.job = job.id;

  const top = document.createElement("div");
  top.className = "job-top";

  const image = document.createElement("img");
  image.className = "job-thumb";
  image.src = job.thumbnail;
  image.alt = "";
  image.loading = "lazy";
  image.referrerPolicy = "no-referrer";
  image.addEventListener("error", () => image.remove(), { once: true });

  const info = document.createElement("div");
  info.className = "job-info";
  const title = document.createElement("div");
  title.className = "job-title";
  title.textContent = job.title;
  const sub = document.createElement("div");
  sub.className = "job-sub";
  sub.textContent = job.kind === "playlist"
    ? `Playlist · ${job.quality_label}`
    : `${job.channel || "YouTube"} · ${job.quality_label}`;
  info.append(title, sub);

  const badge = document.createElement("span");
  badge.className = `job-status ${jobStatusClass(job.status)}`.trim();
  badge.textContent = statusLabel(job.status);
  top.append(image, info, badge);

  item.append(top);

  const active = ["downloading", "processing"].includes(job.status);
  const queued = job.status === "queued";
  if (active || queued || job.status === "completed") {
    const progress = document.createElement("div");
    progress.className = `job-progress${queued ? " is-indeterminate" : ""}`;
    const bar = document.createElement("span");
    bar.style.width = `${job.status === "completed" ? 100 : job.percent}%`;
    progress.append(bar);
    const meta = document.createElement("div");
    meta.className = "job-meta";
    const left = document.createElement("span");
    if (job.status === "completed") {
      left.textContent = job.filename;
    } else if (job.downloaded_bytes) {
      left.textContent = `${formatBytes(job.downloaded_bytes)}${
        job.total_bytes ? ` / ${formatBytes(job.total_bytes)}` : ""
      }`;
    } else {
      left.textContent = queued ? "Waiting to start" : "Starting";
    }
    const right = document.createElement("span");
    if (job.status === "downloading") {
      const speed = job.speed ? `${formatBytes(job.speed)}/s` : "";
      const eta = job.eta !== null && job.eta !== undefined ? `${formatEta(job.eta)} left` : "";
      right.textContent = [`${Math.floor(job.percent)}%`, speed, eta].filter(Boolean).join(" · ");
    }
    meta.append(left, right);
    item.append(progress, meta);
  }

  if (job.error) {
    const error = document.createElement("div");
    error.className = "job-error";
    error.textContent = job.error;
    item.append(error);
  }
  if (job.warning) {
    const warning = document.createElement("div");
    warning.className = "job-warning";
    warning.textContent = job.warning;
    item.append(warning);
  }

  const actions = document.createElement("div");
  actions.className = "job-actions";
  if (job.status === "completed" && job.stream_path) {
    const play = document.createElement("button");
    play.type = "button";
    play.className = "small-button";
    play.dataset.jobAction = "play";
    play.append(icon("play"), document.createTextNode(`Play in ${playerLabel()}`));
    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "small-button";
    copy.dataset.jobAction = "copy";
    copy.append(document.createTextNode("Copy URL"));
    actions.append(play, copy);
  }
  if (["queued", "downloading", "processing"].includes(job.status)) {
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "small-button danger";
    cancel.dataset.jobAction = "cancel";
    cancel.append(icon("cancel"), document.createTextNode("Cancel"));
    actions.append(cancel);
  }
  if (actions.childElementCount) item.append(actions);
  return item;
}

function renderJobs() {
  elements.jobsList.replaceChildren();
  const jobs = state.jobs;
  const active = jobs.filter((job) => ["queued", "downloading", "processing"].includes(job.status));
  elements.jobsEmpty.classList.toggle("is-visible", jobs.length === 0);
  elements.jobsList.hidden = jobs.length === 0;
  elements.jobsSubtitle.textContent = active.length
    ? `${active.length} active · ${jobs.length} total`
    : `${jobs.length} finished`;
  for (const job of jobs) {
    elements.jobsList.append(createJob(job));
  }
  const count = active.length;
  elements.jobCount.textContent = String(count);
  elements.jobCount.hidden = count === 0;
}

async function loadJobs() {
  if (state.jobsBusy) return;
  state.jobsBusy = true;
  try {
    const data = await api("/api/jobs");
    state.jobs = data.jobs;
    renderJobs();
  } catch {
    return;
  } finally {
    state.jobsBusy = false;
  }
}

async function handleJobAction(jobId, action) {
  const job = state.jobs.find((item) => item.id === jobId);
  try {
    if (action === "play") {
      if (!job?.stream_path) {
        showToast("This download is not ready", "error");
        return;
      }
      launchProtocol(playerLaunchUrl(job));
      showToast(`Opening “${job.title}” in ${playerLabel()}`, "success");
      return;
    }
    if (action === "copy") {
      if (!job?.stream_path) {
        showToast("This download is not ready", "error");
        return;
      }
      await copyText(absoluteStreamUrl(job));
      showToast("Stream URL copied", "success");
      return;
    }
    if (action === "cancel") {
      await api(`/api/jobs/${jobId}/cancel`, {
        method: "POST",
        body: "{}",
      });
      showToast("Download cancelled");
    }
    await loadJobs();
  } catch (error) {
    showToast(error.message, "error");
  }
}

function initializeControls() {
  elements.sortSelect.value = state.sort;
  elements.qualitySelect.value = state.quality;

  elements.feedTabs.forEach((tab) => {
    tab.addEventListener("click", () => setFeed(tab.dataset.feed));
  });

  elements.refreshBtn.addEventListener("click", () => {
    loadFeed(true);
    loadSubscriptions(true);
    if (state.channelId) {
      state.channelPlaylists = [];
      loadChannelPlaylists();
    }
  });

  elements.searchInput.addEventListener("input", () => {
    state.query = elements.searchInput.value;
    renderFeed();
    renderFeedMeta();
  });

  elements.searchInput.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    runSearch();
  });

  elements.searchBtn.addEventListener("click", runSearch);

  elements.sortSelect.addEventListener("change", () => {
    state.sort = elements.sortSelect.value;
    store(STORAGE.sort, state.sort);
    renderFeed();
  });

  elements.loadMoreBtn.addEventListener("click", () => loadFeed(false, true));

  elements.channelSelect.addEventListener("change", () => {
    const selected = elements.channelSelect.selectedOptions[0];
    state.channelId = elements.channelSelect.value;
    state.channelName = state.channelId ? selected?.textContent || "" : "";
    state.feedData = null;
    state.videos = [];
    state.nextOffset = 0;
    state.hasMore = false;
    state.loading = false;
    state.loadingMore = false;
    state.feedRequest += 1;
    state.channelPlaylists = [];
    state.playlistsLoading = false;
    state.feed = "subscriptions";
    selectFeedTab("subscriptions");
    updateSearchUi();
    renderLoadMore();
    renderPlaylists();
    if (state.channelId) loadChannelPlaylists();
    loadFeed();
  });

  elements.qualitySelect.addEventListener("change", () => {
    state.quality = elements.qualitySelect.value;
    store(STORAGE.quality, state.quality);
  });

  elements.feedContent.addEventListener("click", (event) => {
    const channelBtn = event.target.closest(".channel-link[data-channel-id]");
    if (channelBtn) {
      openChannelPage(channelBtn.dataset.channelId, channelBtn.dataset.channelName || "");
      return;
    }
    const button = event.target.closest("[data-action]");
    if (!button) return;
    const card = button.closest(".card");
    if (!card) return;
    const video = state.videos.find((item) => item.id === card.dataset.id);
    if (!video) return;
    if (button.dataset.action === "browser") {
      openBrowserPlayer(video, button);
    } else if (button.dataset.action === "download") {
      downloadVideo(video);
    } else if (button.dataset.action === "comments") {
      openComments(video);
    }
  });

  elements.playlistsList?.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-playlist-action]");
    if (!button) return;
    const playlistId = button.dataset.playlistId;
    const playlistTitle = button.dataset.playlistTitle || "Playlist";
    if (!playlistId) return;
    button.disabled = true;
    try {
      await api("/api/download_playlist", {
        method: "POST",
        body: JSON.stringify({
          playlist_id: playlistId,
          title: playlistTitle,
          channel: state.channelName || "",
          quality: state.quality,
        }),
      });
      showToast(`Downloading playlist “${playlistTitle}”`, "success");
      openDrawer();
      await loadJobs();
    } catch (error) {
      showToast(error.message, "error");
    } finally {
      button.disabled = false;
    }
  });

  elements.playlistsToggle?.addEventListener("click", () => {
    setPlaylistsCollapsed(!state.playlistsCollapsed);
  });

  elements.closePlayerBtn.addEventListener("click", closeBrowserPlayer);
  elements.browserPlayer.addEventListener("click", (event) => {
    if (event.target === elements.browserPlayer) closeBrowserPlayer();
  });

  elements.downloadsBtn.addEventListener("click", () => {
    if (elements.jobsPanel.classList.contains("is-open")) closeDrawer();
    else openDrawer();
  });
  elements.closeJobsBtn.addEventListener("click", closeDrawer);
  elements.scrim.addEventListener("click", closeDrawer);

  elements.jobsList.addEventListener("click", (event) => {
    const button = event.target.closest("[data-job-action]");
    if (!button) return;
    const job = button.closest(".job");
    if (!job) return;
    handleJobAction(job.dataset.job, button.dataset.jobAction);
  });

  elements.clearJobsBtn.addEventListener("click", async () => {
    try {
      await api("/api/downloads/clear", { method: "POST", body: "{}" });
      await loadJobs();
    } catch (error) {
      showToast(error.message, "error");
    }
  });

  document.addEventListener("keydown", (event) => {
    const target = event.target;
    const typing =
      target instanceof HTMLInputElement ||
      target instanceof HTMLTextAreaElement ||
      target instanceof HTMLSelectElement ||
      target?.isContentEditable;
    if (event.key === "Escape") {
      if (!elements.browserPlayer.hidden) {
        closeBrowserPlayer();
        return;
      }
      if (elements.jobsPanel.classList.contains("is-open")) {
        closeDrawer();
        return;
      }
      if (state.query) {
        state.query = "";
        elements.searchInput.value = "";
        renderFeed();
        renderFeedMeta();
      }
      return;
    }
    if (typing || event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.key === "/") {
      event.preventDefault();
      elements.searchInput.focus();
    } else if (event.key.toLowerCase() === "r") {
      event.preventDefault();
      loadFeed(true);
    } else if (event.key.toLowerCase() === "g") {
      event.preventDefault();
      state.group = state.group === "channel" ? "none" : "channel";
      store(STORAGE.group, state.group);
      renderFeed();
    }
  });

  window.setInterval(() => {
    if (document.hidden) return;
    const active = state.jobs.some((job) =>
      ["queued", "downloading", "processing"].includes(job.status),
    );
    if (active || elements.jobsPanel.classList.contains("is-open")) loadJobs();
  }, 1600);
}

initializeControls();
updateSearchUi();
renderSkeletons();
loadStatus();
loadSubscriptions();
loadFeed();
loadJobs();
