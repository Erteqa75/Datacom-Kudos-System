const authPanel = document.querySelector("#auth-panel");
const dashboard = document.querySelector("#dashboard");
const authForm = document.querySelector("#auth-form");
const authError = document.querySelector("#auth-error");
const authSubmit = document.querySelector("#auth-submit");
const authSwitch = document.querySelector("#auth-switch");
const authSwitchCopy = document.querySelector("#auth-switch-copy");
const displayNameField = document.querySelector("#display-name-field");
const authHelp = document.querySelector("#auth-help");
const recipientSelect = document.querySelector("#recipient");
const messageInput = document.querySelector("#message");
const characterCount = document.querySelector("#character-count");
const feed = document.querySelector("#feed");

let currentUser = null;
let csrfToken = "";
let registering = false;

async function request(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...options.headers };
  if (csrfToken && options.method && options.method !== "GET") {
    headers["X-CSRF-Token"] = csrfToken;
  }
  const response = await fetch(path, { ...options, headers, credentials: "same-origin" });
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401 && currentUser) {
      showAuth();
    }
    throw new Error(data.error || "Something went wrong. Please try again.");
  }
  return data;
}

function showAuth() {
  currentUser = null;
  csrfToken = "";
  authPanel.classList.remove("hidden");
  dashboard.classList.add("hidden");
}

function showDashboard(user, csrf) {
  currentUser = user;
  csrfToken = csrf;
  authPanel.classList.add("hidden");
  dashboard.classList.remove("hidden");
  document.querySelector("#account-name").textContent = user.display_name;
  document.querySelector("#admin-badge").classList.toggle("hidden", !user.is_admin);
  loadDashboard();
}

function setAuthMode(createAccount) {
  registering = createAccount;
  displayNameField.classList.toggle("hidden", !registering);
  document.querySelector("#auth-display-name").required = registering;
  document.querySelector("#auth-password").autocomplete = registering ? "new-password" : "current-password";
  authSubmit.textContent = registering ? "Create account" : "Sign in";
  authSwitchCopy.textContent = registering ? "Already have an account?" : "New to Kudos?";
  authSwitch.textContent = registering ? "Sign in" : "Create an account";
  authHelp.textContent = registering
    ? "Choose a password with at least 12 characters."
    : "Use the account provided by your team administrator.";
  authError.textContent = "";
}

function initials(name) {
  return name.trim().split(/\s+/).slice(0, 2).map((part) => part[0] || "").join("");
}

function formatDate(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
}

function createFeedCard(entry) {
  const article = document.createElement("article");
  article.className = "feed-card";

  const meta = document.createElement("div");
  meta.className = "feed-meta";
  const people = document.createElement("div");
  people.className = "people";

  const avatar = document.createElement("span");
  avatar.className = "avatar";
  avatar.setAttribute("aria-hidden", "true");
  avatar.textContent = initials(entry.sender_name);
  const sender = document.createElement("span");
  sender.textContent = entry.sender_name;
  const arrow = document.createElement("span");
  arrow.className = "arrow";
  arrow.setAttribute("aria-hidden", "true");
  arrow.textContent = "→";
  const recipient = document.createElement("span");
  recipient.textContent = entry.recipient_name;
  people.append(avatar, sender, arrow, recipient);

  const date = document.createElement("time");
  date.className = "feed-date";
  date.dateTime = entry.created_at;
  date.textContent = formatDate(entry.created_at);
  meta.append(people, date);

  const message = document.createElement("p");
  message.className = "feed-message";
  message.textContent = entry.message;
  article.append(meta, message);

  if (currentUser.is_admin) {
    const actions = document.createElement("div");
    actions.className = "moderation-actions";
    const hide = document.createElement("button");
    hide.type = "button";
    hide.textContent = "Hide message";
    hide.addEventListener("click", () => moderate(entry.id, false));
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Delete";
    remove.addEventListener("click", () => moderate(entry.id, true));
    actions.append(hide, remove);
    article.append(actions);
  }
  return article;
}

async function loadFeed() {
  const data = await request("/api/kudos");
  feed.replaceChildren();
  if (data.kudos.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-feed";
    empty.textContent = "No kudos yet. Be the first to recognize a teammate.";
    feed.append(empty);
    return;
  }
  data.kudos.forEach((entry) => feed.append(createFeedCard(entry)));
}

async function loadUsers() {
  const data = await request("/api/users");
  recipientSelect.replaceChildren();
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = data.users.length ? "Choose a colleague" : "No colleagues yet";
  recipientSelect.append(placeholder);
  data.users.forEach((user) => {
    const option = document.createElement("option");
    option.value = user.id;
    option.textContent = user.display_name;
    recipientSelect.append(option);
  });
  recipientSelect.disabled = data.users.length === 0;
}

async function loadDashboard() {
  try {
    await Promise.all([loadUsers(), loadFeed()]);
  } catch (error) {
    showStatus(error.message, true);
  }
}

function showStatus(message, isError = false) {
  const status = document.querySelector("#compose-status");
  status.textContent = message;
  status.className = `status-message${message ? (isError ? " error" : " success") : ""}`;
}

async function moderate(id, remove) {
  const action = remove ? "permanently delete" : "hide";
  if (remove && !window.confirm("Delete this kudos permanently?")) return;
  const reason = window.prompt(`Why should this message be ${action}?`);
  if (!reason || !reason.trim()) return;
  try {
    await request(remove ? `/api/kudos/${id}` : `/api/kudos/${id}/hide`, {
      method: remove ? "DELETE" : "POST",
      body: JSON.stringify({ reason }),
    });
    await loadFeed();
  } catch (error) {
    window.alert(error.message);
  }
}

authSwitch.addEventListener("click", () => setAuthMode(!registering));

authForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  authError.textContent = "";
  const form = new FormData(authForm);
  const payload = {
    username: form.get("username"),
    password: form.get("password"),
  };
  if (registering) payload.display_name = form.get("display_name");
  try {
    const data = await request(registering ? "/api/register" : "/api/login", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    authForm.reset();
    setAuthMode(false);
    showDashboard(data.user, data.csrf_token);
  } catch (error) {
    authError.textContent = error.message;
  }
});

document.querySelector("#kudos-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  showStatus("");
  try {
    await request("/api/kudos", {
      method: "POST",
      body: JSON.stringify({
        recipient_id: Number(recipientSelect.value),
        message: messageInput.value,
      }),
    });
    messageInput.value = "";
    characterCount.textContent = "0 / 500";
    showStatus("Kudos sent. Thanks for recognizing a teammate!");
    await loadFeed();
  } catch (error) {
    showStatus(error.message, true);
  }
});

messageInput.addEventListener("input", () => {
  characterCount.textContent = `${messageInput.value.length} / 500`;
});

document.querySelector("#refresh-feed").addEventListener("click", async () => {
  try {
    await loadFeed();
  } catch (error) {
    showStatus(error.message, true);
  }
});

document.querySelector("#sign-out").addEventListener("click", async () => {
  let signOutError = "";
  try {
    await request("/api/logout", { method: "POST", body: "{}" });
  } catch (error) {
    signOutError = error.message;
  } finally {
    showAuth();
    authError.textContent = signOutError;
  }
});

async function start() {
  setAuthMode(false);
  try {
    const data = await request("/api/me");
    showDashboard(data.user, data.csrf_token);
  } catch (error) {
    showAuth();
    if (error.message !== "Please sign in.") {
      authError.textContent = "Unable to connect to Kudos. Check the server and try again.";
    }
  }
}

start();
