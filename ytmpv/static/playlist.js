const $ = (selector, root = document) => root.querySelector(selector);
const ICONS = {
  play: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l10.5-6.5L8 5.5Z" fill="currentColor" stroke="none"/></svg>',
  download: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v12m0 0 4-4m-4 4-4-4M5 21h14"/></svg>',
  browser: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m10 9 5 3-5 3V9Z"/></svg>',
  comments: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12a8 8 0 0 1-8 8H8l-4 3v-6.2A8 8 0 1 1 21 12Z"/></svg>',
};
function icon(name) {
  const t = document.createElement("template");
  t.innerHTML = ICONS[name] || "";
  return t.content.firstElementChild;
}
function fmtViews(count){if(count==null||count==="")return"";const n=Number(count);if(!Number.isFinite(n))return"";try{return new Intl.NumberFormat(undefined,{notation:"compact",maximumFractionDigits:1}).format(n)+" views";}catch{return n+" views";}}
function fmtPub(ts){if(!ts)return"";const d=new Date(Number(ts)*1000);if(Number.isNaN(d.getTime()))return"";try{return new Intl.DateTimeFormat(undefined,{month:"short",day:"numeric",year:"numeric"}).format(d);}catch{return d.toLocaleDateString();}}
function showToast(message, kind = "") {
  const box = $("#toasts");
  if (!box) return;
  const toast = document.createElement("div");
  toast.className = `toast${kind ? ` is-${kind}` : ""}`;
  toast.textContent = message;
  box.append(toast);
  setTimeout(() => {
    toast.style.opacity = "0";
    toast.style.transform = "translateY(5px)";
    setTimeout(() => toast.remove(), 220);
  }, 4200);
}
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
  const res = await fetch(path, config);
  if (res.status === 401) { window.location.href = "/login"; throw new Error("Authentication required"); }
  let data = null;
  try { data = await res.json(); } catch { data = null; }
  if (!res.ok) throw new Error((data && data.error) || `Request failed (${res.status})`);
  return data;
}
const params = new URLSearchParams(window.location.search);
const playlistId = params.get("list") || "";
let videos = [];
let nextOffset = 0;
let hasMore = false;
let playlistTitle = "Playlist";
let playlistChannel = "";

function renderCards() {
  const root = $("#playlistContent");
  root.replaceChildren();
  const grid = document.createElement("div");
  grid.className = "feed-grid";
  grid.style.gridTemplateColumns = "repeat(auto-fill,minmax(280px,1fr))";
  grid.style.gap = "1rem";
  for (const video of videos) {
    const card = document.createElement("article");
    card.className = "card";
    card.dataset.id = video.id;
    const thumb = document.createElement("div");
    thumb.className = "thumb";
    const img = document.createElement("img");
    img.src = video.thumbnail;
    img.alt = "";
    img.loading = "lazy";
    img.referrerPolicy = "no-referrer";
    img.addEventListener("error", () => img.remove(), { once: true });
    const shade = document.createElement("span");
    shade.className = "thumb-shade";
    const hit = document.createElement("button");
    hit.type = "button";
    hit.className = "thumb-hit";
    hit.dataset.action = "browser";
    hit.setAttribute("aria-label", `Play ${video.title} in browser`);
    const actions = document.createElement("div");
    actions.className = "thumb-actions";
    const b = (label, ic, act, primary=false) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `action${primary?" primary":""}`;
      btn.dataset.action = act;
      const g = icon(ic);
      if (g) btn.append(g);
      const t = document.createElement("span");
      t.textContent = label;
      btn.append(t);
      return btn;
    };
    actions.append(
      b("Watch","play","browser",true),
      b("Comments","comments","comments"),
    );
    thumb.append(img, shade, hit, actions);
    if (video.duration != null) {
      const dur = document.createElement("span");
      dur.className = "duration-badge";
      const s = Math.floor(Number(video.duration));
      dur.textContent = s>=3600 ? `${Math.floor(s/3600)}:${String(Math.floor((s%3600)/60)).padStart(2,"0")}:${String(s%60).padStart(2,"0")}` : `${Math.floor(s/60)}:${String(s%60).padStart(2,"0")}`;
      thumb.append(dur);
    }
    const body = document.createElement("div");
    body.className = "card-body";
    const title = document.createElement("h3");
    title.className = "card-title";
    title.textContent = video.title;
    const ch = document.createElement("div");
    ch.className = "channel-row";
    const chName = document.createElement("span");
    chName.className = "channel-name";
    chName.textContent = video.channel || "YouTube";
    ch.append(chName);
    const meta = document.createElement("div");
    meta.className = "video-meta";
    const parts = [];
    const pub = fmtPub(video.timestamp); if (pub) parts.push(pub);
    if (parts.length) meta.textContent = parts.join(" · ");
    if (parts.length) body.append(title, ch, meta); else body.append(title, ch);
    card.append(thumb, body);
    grid.append(card);
  }
  root.append(grid);
  root.querySelectorAll("[data-action]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      const card = e.target.closest(".card");
      const vid = videos.find((v) => v.id === card?.dataset.id);
      if (!vid) return;
      const act = btn.dataset.action;
      if (act === "browser") {
        const embed = new URL(`https://www.youtube.com/embed/${encodeURIComponent(vid.id)}`);
        embed.searchParams.set("autoplay","1"); embed.searchParams.set("rel","0");
        $("#browserPlayerTitle").textContent = vid.title;
        $("#browserFrame").src = embed.toString();
        $("#browserPlayer").hidden = false;
        document.body.style.overflow = "hidden";
      } else if (act === "comments") {
        const u = new URL("/comments", location.origin);
        u.searchParams.set("video_id", vid.id);
        window.open(u.toString(), "_blank", "noopener,noreferrer");
      }
    });
  });
}

async function loadMore() {
  const btn = $("#playlistLoadMore");
  btn.disabled = true;
  try {
    const res = await fetch(`/api/playlist?list=${encodeURIComponent(playlistId)}&offset=${nextOffset}&limit=50`);
    if (res.status === 401) { window.location.href = "/login"; throw new Error("Authentication required"); }
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed");
    videos = videos.concat(data.videos || []);
    nextOffset = data.next_offset ?? (nextOffset + (data.videos||[]).length);
    hasMore = !!data.has_more;
    renderCards();
    $("#playlistLoadMoreLabel").textContent = `${videos.length} loaded`;
    $("#playlistMore").hidden = !hasMore;
    playlistTitle = data.query || playlistTitle;
    $("#playlistTitle").textContent = playlistTitle;
  } catch (e) {
    showToast(e.message, "error");
  } finally {
    btn.disabled = false;
  }
}

async function init() {
  if (!playlistId) {
    $("#playlistTitle").textContent = "Missing playlist";
    $("#playlistSubtitle").textContent = "No ?list= provided.";
    return;
  }
  try {
    const res = await fetch(`/api/playlist?list=${encodeURIComponent(playlistId)}&limit=50&offset=0`);
    if (res.status === 401) { window.location.href = "/login"; throw new Error("Authentication required"); }
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed to load playlist");
    videos = data.videos || [];
    nextOffset = data.next_offset ?? videos.length;
    hasMore = !!data.has_more;
    playlistTitle = data.query || "Playlist";
    $("#playlistTitle").textContent = playlistTitle;
    $("#playlistSubtitle").textContent = `${data.count} videos${hasMore?"+":""}`;
    renderCards();
    $("#playlistMore").hidden = !hasMore;
    $("#playlistLoadMoreLabel").textContent = `${videos.length} loaded`;
    $("#downloadPlaylistBtn").hidden = false;
    $("#downloadPlaylistBtn").onclick = async () => {
      try {
        await api("/api/download_playlist",{method:"POST",body:JSON.stringify({playlist_id:playlistId,title:playlistTitle,channel:"",quality:"best"})});
        showToast("Playlist download started","success");
      } catch (e) { showToast(e.message,"error"); }
    };
    $("#playlistLoadMore").onclick = loadMore;
  } catch (e) {
    $("#playlistTitle").textContent = "Could not load playlist";
    $("#playlistSubtitle").textContent = e.message;
    showToast(e.message, "error");
  }
  $("#closePlayerBtn").onclick = () => { $("#browserPlayer").hidden=true; $("#browserFrame").src="about:blank"; document.body.style.overflow=""; };
  $("#browserPlayer").onclick = (e) => { if (e.target.id==="browserPlayer") { $("#browserPlayer").hidden=true; $("#browserFrame").src="about:blank"; document.body.style.overflow=""; } };
}
init();
