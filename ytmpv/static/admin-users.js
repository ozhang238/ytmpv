const $ = (selector, root = document) => root.querySelector(selector);

const state = {
  currentUser: null,
  users: [],
};

const elements = {
  meta: $("#adminMeta"),
  notice: $("#adminNotice"),
  form: $("#createUserForm"),
  username: $("#newUsername"),
  password: $("#newPassword"),
  isAdmin: $("#newIsAdmin"),
  submit: $("#createUserForm button[type=submit]"),
  usersList: $("#usersList"),
  toasts: $("#toasts"),
};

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

function formatCreated(value) {
  if (!value) return "";
  const date = new Date(Number(value) * 1000);
  if (Number.isNaN(date.getTime())) return "";
  try {
    return new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(date);
  } catch {
    return date.toLocaleDateString();
  }
}

async function loadUsers() {
  try {
    const data = await api("/api/admin/users");
    state.users = Array.isArray(data.users) ? data.users : [];
    elements.meta.textContent = `${state.users.length} user${state.users.length === 1 ? "" : "s"}`;
    setNotice(null);
    renderUsers();
  } catch (error) {
    elements.meta.textContent = "Unavailable";
    setNotice(`Could not load users: ${error.message}`);
    elements.usersList.replaceChildren();
    showToast(error.message, "error");
  }
}

function resetForm(user) {
  const form = document.createElement("form");
  form.className = "admin-reset-form";
  form.hidden = true;

  const input = document.createElement("input");
  input.type = "password";
  input.autocomplete = "new-password";
  input.minLength = 8;
  input.required = true;
  input.placeholder = "New password (min 8)";
  input.setAttribute("aria-label", `New password for ${user.username}`);

  const save = document.createElement("button");
  save.type = "submit";
  save.className = "small-button";
  save.textContent = "Save password";

  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "small-button";
  cancel.textContent = "Cancel";
  cancel.addEventListener("click", () => {
    form.hidden = true;
    input.value = "";
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const password = input.value;
    if (password.length < 8) {
      showToast("Password must be at least 8 characters", "error");
      return;
    }
    save.disabled = true;
    try {
      const data = await api(`/api/admin/users/${user.id}/password`, {
        method: "POST",
        body: JSON.stringify({ password }),
      });
      if (data.logged_out) {
        window.location.replace("/login");
        return;
      }
      showToast(`Password updated for ${user.username}`, "success");
      form.hidden = true;
      input.value = "";
      await loadUsers();
    } catch (error) {
      showToast(error.message, "error");
    } finally {
      save.disabled = false;
    }
  });

  form.append(input, save, cancel);
  return form;
}

function createUserRow(user) {
  const row = document.createElement("article");
  row.className = "admin-user";
  row.dataset.userId = String(user.id);

  const main = document.createElement("div");
  main.className = "admin-user-main";

  const nameLine = document.createElement("div");
  nameLine.className = "admin-user-name";
  nameLine.append(document.createTextNode(user.username));
  if (state.currentUser && user.id === state.currentUser.id) {
    const you = document.createElement("span");
    you.className = "admin-you";
    you.textContent = "you";
    nameLine.append(you);
  }
  if (user.is_admin) {
    const badge = document.createElement("span");
    badge.className = "admin-badge";
    badge.textContent = "Admin";
    nameLine.append(badge);
  }
  if (user.disabled) {
    const badge = document.createElement("span");
    badge.className = "admin-badge is-off";
    badge.textContent = "Disabled";
    nameLine.append(badge);
  }

  const meta = document.createElement("div");
  meta.className = "admin-user-meta";
  const created = formatCreated(user.created_at);
  meta.textContent = created ? `Created ${created}` : `ID ${user.id}`;
  main.append(nameLine, meta);

  const actions = document.createElement("div");
  actions.className = "admin-user-actions";

  if (!state.currentUser || user.id !== state.currentUser.id) {
    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = user.disabled ? "small-button" : "small-button danger";
    toggle.textContent = user.disabled ? "Enable" : "Disable";
    toggle.addEventListener("click", async () => {
      toggle.disabled = true;
      try {
        await api(`/api/admin/users/${user.id}/${user.disabled ? "enable" : "disable"}`, {
          method: "POST",
          body: "{}",
        });
        showToast(`${user.username} ${user.disabled ? "enabled" : "disabled"}`, "success");
        await loadUsers();
      } catch (error) {
        showToast(error.message, "error");
        toggle.disabled = false;
      }
    });
    actions.append(toggle);
  }

  const resetButton = document.createElement("button");
  resetButton.type = "button";
  resetButton.className = "small-button";
  resetButton.textContent = "Reset password";
  const form = resetForm(user);
  resetButton.addEventListener("click", () => {
    form.hidden = !form.hidden;
    if (!form.hidden) {
      const input = form.querySelector("input");
      if (input) input.focus();
    }
  });
  actions.append(resetButton);

  row.append(main, actions, form);
  return row;
}

function renderUsers() {
  elements.usersList.replaceChildren();
  if (!state.users.length) {
    const empty = document.createElement("p");
    empty.className = "settings-help";
    empty.textContent = "No users found.";
    elements.usersList.append(empty);
    return;
  }
  for (const user of state.users) elements.usersList.append(createUserRow(user));
}

elements.form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const username = elements.username.value.trim();
  const password = elements.password.value;
  const isAdmin = elements.isAdmin.checked;
  if (!username || password.length < 8) {
    showToast("Enter a username and a password of at least 8 characters", "error");
    return;
  }
  elements.submit.disabled = true;
  try {
    await api("/api/admin/users", {
      method: "POST",
      body: JSON.stringify({ username, password, is_admin: isAdmin }),
    });
    elements.form.reset();
    showToast(`Created user ${username}`, "success");
    await loadUsers();
  } catch (error) {
    showToast(error.message, "error");
  } finally {
    elements.submit.disabled = false;
  }
});

async function init() {
  try {
    const data = await api("/api/me");
    state.currentUser = data.user;
    if (!data.user || !data.user.is_admin) {
      window.location.replace("/settings");
      return;
    }
    await loadUsers();
  } catch (error) {
    setNotice(error.message);
  }
}

init();
