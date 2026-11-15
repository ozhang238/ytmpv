const $ = (selector, root = document) => root.querySelector(selector);

const params = new URLSearchParams(window.location.search);
const videoId = (params.get("video_id") || "").trim();

const QUALITY_KEY = "ytmpv.quality";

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

const state = {
  limit: 300,
  nextLimit: null,
  hasMore: false,
  data: null,
  loading: false,
  status: null,
  quality: stored(QUALITY_KEY, "best"),
};

const elements = {
  videoHeader: $("#videoHeader"),
  videoThumb: $("#videoThumb"),
  videoChannel: $("#videoChannel"),
  videoTitle: $("#videoTitle"),
  videoMeta: $("#videoMeta"),
  watchBtn: $("#watchBtn"),
  browserBtn: $("#browserBtn"),
  downloadBtn: $("#downloadBtn"),
  qualitySelect: $("#qualitySelect"),
  commentsMeta: $("#commentsMeta"),
  commentsNotice: $("#commentsNotice"),
  commentsContent: $("#commentsContent"),
  commentsMore: $("#commentsMore"),
  commentsMoreBtn: $("#commentsMoreBtn"),
  commentsMoreLabel: $("#commentsMoreLabel"),
  browserPlayer: $("#browserPlayer"),
  browserPlayerTitle: $("#browserPlayerTitle"),
  browserFrame: $("#browserFrame"),
  closePlayerBtn: $("#closePlayerBtn"),
  toasts: $("#toasts"),
};

async function api(path, options = {}) {
  const config = { ...options };
  config.headers = { ...(options.headers || {}) };
  if (config.body) {
    config.headers["Content-Type"] = "application/json";
  }
  const response = await fetch(path, config);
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

function hashHue(text) {
  let hash = 0;
  for (let index = 0; index < text.length; index += 1) {
    hash = (hash * 31 + text.charCodeAt(index)) >>> 0;
  }
  return hash % 360;
}

function channelAvatar(name) {
  const avatar = document.createElement("span");
  avatar.className = "channel-avatar comment-avatar";
  avatar.style.setProperty("--avatar-hue", String(hashHue(name || "YouTube")));
  const label = (name || "Y").trim().replace(/^@/, "");
  avatar.textContent = label.charAt(0).toUpperCase() || "Y";
  avatar.setAttribute("aria-hidden", "true");
  return avatar;
}

function formatCount(value) {
  const number = Number(value) || 0;
  return new Intl.NumberFormat().format(number);
}

function formatCommentTime(comment) {
  if (comment.time_text) return comment.time_text;
  if (comment.timestamp) {
    return new Date(comment.timestamp * 1000).toLocaleDateString([], {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  }
  return "";
}

function setNotice(message) {
  elements.commentsNotice.replaceChildren();
  if (!message) {
    elements.commentsNotice.hidden = true;
    return;
  }
  elements.commentsNotice.hidden = false;
  elements.commentsNotice.textContent = message;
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

function updateWatchAvailability() {
  if (!state.status) return;
  const available = Boolean(state.status.mpv.available);
  elements.watchBtn.disabled = !available;
  elements.watchBtn.title = available ? "Watch in MPV" : "mpv is not available";
}

async function loadStatus() {
  try {
    state.status = await api("/api/status");
    updateWatchAvailability();
  } catch {
    state.status = null;
  }
}

async function watchVideo() {
  if (!state.data) return;
  if (state.status && !state.status.mpv.available) {
    showToast("mpv is not available", "error");
    return;
  }
  const button = elements.watchBtn;
  const original = button.innerHTML;
  button.disabled = true;
  button.textContent = "Opening…";
  try {
    await api("/api/stream", {
      method: "POST",
      body: JSON.stringify({
        video_id: state.data.video_id,
        title: state.data.title,
        quality: state.quality,
      }),
    });
    showToast(`Opening “${state.data.title}” in MPV`, "success");
  } catch (error) {
    showToast(error.message, "error");
  } finally {
    button.innerHTML = original;
    updateWatchAvailability();
  }
}

function openBrowserPlayer() {
  if (!state.data) return;
  const embed = new URL(
    `https://www.youtube.com/embed/${encodeURIComponent(state.data.video_id)}`,
  );
  embed.searchParams.set("autoplay", "1");
  embed.searchParams.set("rel", "0");
  elements.browserPlayerTitle.textContent = state.data.title;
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
  elements.browserBtn.focus();
}

async function downloadVideo() {
  if (!state.data) return;
  const button = elements.downloadBtn;
  const original = button.innerHTML;
  button.disabled = true;
  button.textContent = "Starting…";
  try {
    await api("/api/download", {
      method: "POST",
      body: JSON.stringify({
        video_id: state.data.video_id,
        title: state.data.title,
        channel: state.data.channel,
        thumbnail: state.data.thumbnail,
        quality: state.quality,
        play: false,
      }),
    });
    showToast(
      state.quality === "audio" ? "Audio download started" : "Download started",
      "success",
    );
  } catch (error) {
    showToast(error.message, "error");
  } finally {
    button.innerHTML = original;
  }
}

function buildCommentTree(comments) {
  const byId = new Map(comments.map((comment) => [comment.id, comment]));
  const children = new Map();
  const roots = [];

  for (const comment of comments) {
    if (comment.parent === "root" || !byId.has(comment.parent)) {
      roots.push(comment);
      continue;
    }
    if (!children.has(comment.parent)) children.set(comment.parent, []);
    children.get(comment.parent).push(comment);
  }

  return { roots, children };
}

function countReplies(commentId, children, memo) {
  if (memo.has(commentId)) return memo.get(commentId);
  let count = 0;
  for (const reply of children.get(commentId) || []) {
    count += 1 + countReplies(reply.id, children, memo);
  }
  memo.set(commentId, count);
  return count;
}

function createComment(comment, children, depth, seen, replyCounts) {
  if (seen.has(comment.id)) return null;
  seen.add(comment.id);

  const article = document.createElement("article");
  article.className = "comment";
  article.dataset.depth = String(depth);
  if (depth > 0) article.classList.add("is-reply");
  if (comment.author_is_uploader) article.classList.add("is-owner");

  const main = document.createElement("div");
  main.className = "comment-main";

  const head = document.createElement("div");
  head.className = "comment-head";

  const author = document.createElement("span");
  author.className = "comment-author";
  author.textContent = comment.author;
  head.append(author);

  if (comment.author_is_uploader) {
    const badge = document.createElement("span");
    badge.className = "comment-badge is-owner";
    badge.textContent = "Creator";
    head.append(badge);
  }
  if (comment.author_is_verified) {
    const badge = document.createElement("span");
    badge.className = "comment-badge";
    badge.textContent = "Verified";
    head.append(badge);
  }
  if (comment.is_pinned) {
    const badge = document.createElement("span");
    badge.className = "comment-badge is-pinned";
    badge.textContent = "Pinned";
    head.append(badge);
  }

  const time = formatCommentTime(comment);
  if (time) {
    const stamp = document.createElement("span");
    stamp.className = "comment-time";
    stamp.textContent = time;
    head.append(stamp);
  }

  const text = document.createElement("p");
  text.className = "comment-text";
  text.textContent = comment.text;

  const footer = document.createElement("div");
  footer.className = "comment-footer";
  if (comment.like_count > 0) {
    const likes = document.createElement("span");
    likes.textContent = `${formatCount(comment.like_count)} likes`;
    footer.append(likes);
  }

  main.append(head, text);
  if (footer.childElementCount) main.append(footer);
  article.append(channelAvatar(comment.author), main);

  const replies = children.get(comment.id) || [];
  if (replies.length) {
    const total = countReplies(comment.id, children, replyCounts);
    const replyWord = total === 1 ? "reply" : "replies";
    const showLabel = `View ${formatCount(total)} ${replyWord}`;

    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "comment-replies-toggle";
    toggle.textContent = showLabel;
    toggle.setAttribute("aria-expanded", "false");

    const thread = document.createElement("div");
    thread.className = "comment-replies";
    thread.hidden = true;
    for (const reply of replies) {
      const node = createComment(reply, children, depth + 1, seen, replyCounts);
      if (node) thread.append(node);
    }

    toggle.addEventListener("click", () => {
      const wasHidden = thread.hidden;
      thread.hidden = !wasHidden;
      toggle.setAttribute("aria-expanded", String(wasHidden));
      toggle.textContent = wasHidden ? "Hide replies" : showLabel;
    });

    main.append(toggle, thread);
  }

  return article;
}

function renderLoading() {
  elements.commentsContent.replaceChildren();
  const loading = document.createElement("div");
  loading.className = "comments-loading";
  for (let index = 0; index < 3; index += 1) {
    const skeleton = document.createElement("div");
    skeleton.className = "comment-skeleton";
    skeleton.append(
      document.createElement("span"),
      document.createElement("span"),
      document.createElement("span"),
    );
    loading.append(skeleton);
  }
  elements.commentsContent.append(loading);
}

function renderState(title, text, retry = false) {
  elements.commentsContent.replaceChildren();
  const panel = document.createElement("div");
  panel.className = "comments-state";
  const heading = document.createElement("h3");
  heading.textContent = title;
  const paragraph = document.createElement("p");
  paragraph.textContent = text;
  panel.append(heading, paragraph);
  if (retry) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "load-more-button";
    button.textContent = "Try again";
    button.addEventListener("click", () => loadComments());
    panel.append(button);
  }
  elements.commentsContent.append(panel);
}

function renderMore() {
  const show = Boolean(state.data && state.hasMore && state.nextLimit);
  elements.commentsMore.hidden = !show;
  if (!show) return;
  elements.commentsMoreLabel.textContent = `${state.data.comments.length} comments loaded`;
  elements.commentsMoreBtn.disabled = state.loading;
  elements.commentsMoreBtn.textContent = state.loading ? "Loading…" : "Load more comments";
}

function renderComments(data) {
  state.data = data;
  state.limit = Number(data.limit) || state.limit;
  state.nextLimit = data.next_limit || null;
  state.hasMore = Boolean(data.has_more);

  elements.videoHeader.hidden = false;
  elements.videoThumb.src = data.thumbnail;
  elements.videoThumb.alt = "";
  elements.videoThumb.addEventListener("error", () => elements.videoThumb.remove(), {
    once: true,
  });
  elements.videoChannel.textContent = data.channel;
  elements.videoTitle.textContent = data.title;
  elements.videoMeta.textContent = data.from_cache ? "Cached from YouTube" : "Loaded from YouTube";
  document.title = `${data.title} · Comments`;

  const count = data.comments.length;
  const plus = state.hasMore && state.nextLimit ? "+" : "";
  elements.commentsMeta.textContent = `${count}${plus} comment${count === 1 ? "" : "s"}`;
  setNotice(data.warning);

  if (!count) {
    state.nextLimit = null;
    state.hasMore = false;
    renderState("No comments", data.warning || "This video has no comments to show.");
    renderMore();
    return;
  }

  const tree = buildCommentTree(data.comments);
  const replyCounts = new Map();
  const seen = new Set();
  const list = document.createElement("div");
  list.className = "comment-list";
  for (const root of tree.roots) {
    const node = createComment(root, tree.children, 0, seen, replyCounts);
    if (node) list.append(node);
  }
  elements.commentsContent.replaceChildren(list);
  renderMore();
}

async function loadComments(more = false) {
  if (!videoId) {
    elements.commentsMeta.textContent = "Unavailable";
    renderState("No video selected", "Open this page from a video's Comments button.");
    return;
  }
  if (state.loading) return;

  const target = more ? state.nextLimit : state.limit;
  if (!target) return;

  state.loading = true;
  if (more) {
    renderMore();
  } else {
    elements.commentsMeta.textContent = "Loading…";
    setNotice(null);
    renderLoading();
  }

  try {
    const response = await fetch(
      `/api/comments?video_id=${encodeURIComponent(videoId)}&limit=${target}`,
    );
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    if (!response.ok) {
      throw new Error((data && data.error) || `Request failed (${response.status})`);
    }
    renderComments(data);
  } catch (error) {
    if (more && state.data) {
      setNotice(`Could not load more comments: ${error.message}`);
    } else {
      state.data = null;
      state.nextLimit = null;
      state.hasMore = false;
      elements.commentsMeta.textContent = "Unavailable";
      renderState("Could not load comments", error.message, true);
      renderMore();
    }
  } finally {
    state.loading = false;
    renderMore();
  }
}

elements.commentsMoreBtn.addEventListener("click", () => loadComments(true));
elements.watchBtn.addEventListener("click", watchVideo);
elements.browserBtn.addEventListener("click", openBrowserPlayer);
elements.downloadBtn.addEventListener("click", downloadVideo);
elements.closePlayerBtn.addEventListener("click", closeBrowserPlayer);
elements.browserPlayer.addEventListener("click", (event) => {
  if (event.target === elements.browserPlayer) closeBrowserPlayer();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeBrowserPlayer();
});

const validQuality = [...elements.qualitySelect.options].some(
  (option) => option.value === state.quality,
);
if (!validQuality) state.quality = "best";
elements.qualitySelect.value = state.quality;
elements.qualitySelect.addEventListener("change", () => {
  state.quality = elements.qualitySelect.value;
  store(QUALITY_KEY, state.quality);
});

loadStatus();
loadComments();
