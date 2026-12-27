const root = document.querySelector("#app");
const cities = ["Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"];
const diets = ["veg", "jain", "eggetarian", "nonveg"];
const tokenKey = "twiggy-token";
let history = JSON.parse(sessionStorage.getItem("genie-history") || "[]");
let conversationId = sessionStorage.getItem("genie-conversation") || crypto.randomUUID();
let latestOrderId = sessionStorage.getItem("genie-order") || "";

sessionStorage.setItem("genie-conversation", conversationId);

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  const token = localStorage.getItem(tokenKey);
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(path, { ...options, headers });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return data;
}

function escapeText(value) {
  return String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

function shell(content, signedIn = false) {
  root.innerHTML = `
    <header class="topbar">
      <a class="brand" href="#/"><span class="brand-mark">G</span><span>Twiggy <b>Genie</b></span></a>
      ${signedIn ? `<nav><a href="#/profile">My profile</a><button class="text-button" id="logout">Log out</button></nav>` : ""}
    </header>
    <main>${content}</main>`;
  document.querySelector("#logout")?.addEventListener("click", () => {
    localStorage.removeItem(tokenKey);
    sessionStorage.removeItem("genie-history");
    sessionStorage.removeItem("genie-conversation");
    location.hash = "#/login";
    location.reload();
  });
}

function showError(element, error) {
  element.textContent = error.message || String(error);
  element.hidden = false;
}

function authPage(mode) {
  const signup = mode === "signup";
  shell(`
    <section class="auth-card">
      <div class="eyebrow">YOUR PERSONAL FOOD COMPANION</div>
      <h1>${signup ? "Let's make it delicious." : "Welcome back."}</h1>
      <p class="muted">${signup ? "Create an account to get recommendations that fit you." : "Sign in to pick up where you left off."}</p>
      <form id="auth-form" class="form-grid">
        <label>Email<input name="email" type="email" autocomplete="email" required></label>
        <label>Password<input name="password" type="password" minlength="8" autocomplete="${signup ? "new-password" : "current-password"}" required></label>
        ${signup ? profileFields({ diet: "veg", city: "Bengaluru", budget: 500, allergens: [], address: "" }, true) : ""}
        <p id="form-error" class="error" hidden></p>
        <button class="primary" type="submit">${signup ? "Create account" : "Log in"}</button>
      </form>
      <p class="switch-link">${signup ? "Already have an account?" : "New to Genie?"} <a href="#/${signup ? "login" : "signup"}">${signup ? "Log in" : "Sign up"}</a></p>
    </section>`);
  document.querySelector("#auth-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const error = document.querySelector("#form-error");
    error.hidden = true;
    const payload = { email: form.get("email"), password: form.get("password") };
    if (signup) payload.profile = readProfile(form);
    try {
      const result = await api(`/api/auth/${signup ? "signup" : "login"}`, {
        method: "POST",
        body: JSON.stringify(payload)
      });
      localStorage.setItem(tokenKey, result.token);
      location.hash = signup ? "#/chat" : "#/profile";
    } catch (err) {
      showError(error, err);
    }
  });
}

function profileFields(profile, includeAddress = false) {
  const selectedCity = cities.includes(profile.city) ? profile.city : "Bengaluru";
  return `
    <label>Diet
      <select name="diet" required>${diets.map(diet => `<option value="${diet}" ${profile.diet === diet ? "selected" : ""}>${diet[0].toUpperCase() + diet.slice(1)}</option>`).join("")}</select>
    </label>
    <label>City
      <select name="city" required>${cities.map(city => `<option ${selectedCity === city ? "selected" : ""}>${city}</option>`).join("")}</select>
    </label>
    <label>Allergens <span class="hint">Comma-separated; leave blank if none.</span>
      <input name="allergens" value="${escapeText((profile.allergens || []).join(", "))}" placeholder="peanut, dairy">
    </label>
    <label>Budget (₹)<input name="budget" type="number" min="1" step="1" value="${Number(profile.budget || 500)}" required></label>
    ${includeAddress ? `<label class="wide">Delivery address<input name="address" value="${escapeText(profile.address || "")}" placeholder="Street, area, city"></label>` : ""}
  `;
}

function readProfile(form) {
  return {
    diet: form.get("diet"),
    city: form.get("city"),
    allergens: String(form.get("allergens") || "").split(",").map(value => value.trim()).filter(Boolean),
    budget: Number(form.get("budget")),
    address: String(form.get("address") || "").trim()
  };
}

async function profilePage() {
  shell(`<section class="page-card"><div class="eyebrow">YOUR DETAILS</div><h1>Food profile</h1>
    <p class="muted">Genie uses these preferences to filter every recommendation.</p>
    <form id="profile-form" class="form-grid"></form><p id="form-error" class="error" hidden></p>
    <div class="form-actions"><button class="primary" form="profile-form">Save profile</button><a class="secondary" href="#/chat">Go to chat</a></div>
  </section>`, true);
  const form = document.querySelector("#profile-form");
  try {
    const profile = await api("/api/profile");
    form.innerHTML = profileFields(profile, true);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const error = document.querySelector("#form-error");
      error.hidden = true;
      try {
        await api("/api/profile", { method: "PUT", body: JSON.stringify(readProfile(new FormData(form))) });
        location.hash = "#/chat";
      } catch (err) {
        showError(error, err);
      }
    });
  } catch (err) {
    showError(document.querySelector("#form-error"), err);
  }
}

function addMessage(container, role, text = "") {
  const row = document.createElement("article");
  row.className = `message ${role}`;
  const badge = document.createElement("span");
  badge.className = "message-badge";
  badge.textContent = role === "user" ? "YOU" : "GENIE";
  const body = document.createElement("p");
  body.textContent = text;
  row.append(badge, body);
  container.append(row);
  container.scrollTop = container.scrollHeight;
  return body;
}

function renderCart(cart) {
  const target = document.querySelector("#cart-content");
  if (!target) return;
  target.replaceChildren();
  if (!cart?.items?.length) {
    const empty = document.createElement("p");
    empty.className = "muted empty-cart";
    empty.textContent = "Your cart is empty. Tell Genie what sounds good.";
    target.append(empty);
  } else {
    cart.items.forEach(item => {
      const row = document.createElement("div");
      row.className = "cart-item";
      const name = document.createElement("span");
      name.textContent = `${item.name} × ${item.qty}`;
      const amount = document.createElement("b");
      amount.textContent = `₹${Number(item.price * item.qty).toFixed(0)}`;
      row.append(name, amount);
      target.append(row);
    });
    const total = document.createElement("div");
    total.className = "cart-total";
    total.innerHTML = `<span>Total</span><b>₹${Number(cart.total).toFixed(0)}</b>`;
    target.append(total);
    if (cart.over_budget) {
      const warning = document.createElement("p");
      warning.className = "warning";
      warning.textContent = "This cart is above your budget.";
      target.append(warning);
    }
    const eta = document.createElement("p");
    eta.className = "hint";
    eta.textContent = `Estimated delivery: ${cart.eta_minutes} min`;
    target.append(eta);
  }
}

function toolCall(container, name, args) {
  const item = document.createElement("details");
  item.className = "tool-call";
  item.open = true;
  const summary = document.createElement("summary");
  summary.textContent = `${name} · running`;
  const detail = document.createElement("pre");
  detail.textContent = JSON.stringify(args, null, 2);
  item.append(summary, detail);
  container.append(item);
  return item;
}

function showOrder(order) {
  latestOrderId = order.order_id;
  sessionStorage.setItem("genie-order", latestOrderId);
  const panel = document.querySelector("#order-content");
  if (!panel) return;
  panel.replaceChildren();
  const id = document.createElement("div");
  id.className = "order-id";
  id.textContent = order.order_id;
  const status = document.createElement("div");
  status.className = `status status-${order.status.toLowerCase()}`;
  status.textContent = order.status.replaceAll("_", " ");
  const total = document.createElement("p");
  total.className = "hint";
  total.textContent = `₹${Number(order.total).toFixed(0)} · ${order.address}`;
  panel.append(id, status, total);
}

async function refreshOrder() {
  if (!latestOrderId) return;
  try {
    showOrder(await api(`/api/orders/${encodeURIComponent(latestOrderId)}`));
  } catch (error) {
    const panel = document.querySelector("#order-content");
    if (error.status === 404) {
      latestOrderId = "";
      sessionStorage.removeItem("genie-order");
    }
    if (panel) {
      panel.replaceChildren();
      const message = document.createElement("p");
      message.className = "error";
      message.textContent = `Unable to refresh order status: ${error.message}`;
      panel.append(message);
    }
  }
}

function parseSseLine(data, assistant, calls, chat, status) {
  let event;
  try {
    event = JSON.parse(data);
  } catch {
    return;
  }
  if (event.type === "text") {
    assistant.textContent += event.text;
    chat.scrollTop = chat.scrollHeight;
  } else if (event.type === "tool_call") {
    const card = toolCall(calls, event.name, event.arguments);
    status.set(event.name, card);
  } else if (event.type === "tool_result") {
    const card = status.get(event.name);
    if (card) {
      card.querySelector("summary").textContent = `${event.name} · ${event.result?.error ? "blocked / failed" : "complete"}`;
      const detail = document.createElement("pre");
      detail.textContent = JSON.stringify(event.result, null, 2);
      card.append(detail);
    }
  } else if (event.type === "cart") {
    renderCart(event.cart);
  } else if (event.type === "order") {
    showOrder(event.order);
  } else if (event.type === "safety_notice") {
    assistant.textContent += event.message;
  } else if (event.type === "error") {
    assistant.textContent += (assistant.textContent ? "\n\n" : "") + event.message;
  }
}

function chatPage() {
  if (!localStorage.getItem(tokenKey)) {
    location.hash = "#/login";
    return;
  }
  shell(`
    <section class="chat-layout">
      <div class="chat-main">
        <div class="chat-heading"><div><div class="eyebrow">YOUR PERSONAL FOOD COMPANION</div><h1>What are you craving?</h1></div>
          <button id="new-chat" class="secondary small">New chat</button></div>
        <section id="chat-log" class="chat-log" aria-label="Conversation"></section>
        <form id="chat-form" class="composer">
          <textarea name="message" rows="2" maxlength="4000" placeholder="Try “something less spicy” or “make it two”" required></textarea>
          <button class="primary" type="submit">Send <span aria-hidden="true">↗</span></button>
        </form>
        <p class="fine-print">Genie will show a cart preview and wait for your confirmation before ordering.</p>
      </div>
      <aside class="side-panel">
        <section class="panel"><div class="panel-heading"><h2>Cart preview</h2><span class="live-dot">LIVE</span></div><div id="cart-content"></div></section>
        <section class="panel"><div class="panel-heading"><h2>Order status</h2></div><div id="order-content"><p class="muted">No active order yet.</p></div></section>
        <section class="panel"><div class="panel-heading"><h2>Tool calls</h2></div><div id="tool-calls"><p class="muted">Genie's menu and order actions appear here.</p></div></section>
      </aside>
    </section>`, true);
  const chat = document.querySelector("#chat-log");
  history.forEach(item => addMessage(chat, item.role === "user" ? "user" : "assistant", item.text));
  const calls = document.querySelector("#tool-calls");
  api("/api/cart").then(renderCart).catch(error => {
    const target = document.querySelector("#cart-content");
    if (target) target.textContent = `Unable to load cart: ${error.message}`;
  });
  refreshOrder();
  const poller = window.setInterval(refreshOrder, 12000);
  window.addEventListener("hashchange", () => window.clearInterval(poller), { once: true });
  document.querySelector("#new-chat").addEventListener("click", () => {
    history = [];
    conversationId = crypto.randomUUID();
    sessionStorage.setItem("genie-history", "[]");
    sessionStorage.setItem("genie-conversation", conversationId);
    location.reload();
  });
  document.querySelector("#chat-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const field = form.elements.message;
    const message = field.value.trim();
    if (!message) return;
    field.value = "";
    form.querySelector("button").disabled = true;
    addMessage(chat, "user", message);
    const assistant = addMessage(chat, "assistant", "");
    calls.replaceChildren();
    const status = new Map();
    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${localStorage.getItem(tokenKey)}` },
        body: JSON.stringify({ conversation_id: conversationId, message, history })
      });
      if (!response.ok) {
        const error = await response.json();
        throw new Error(error.error || `Request failed (${response.status})`);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split("\n\n");
        buffer = blocks.pop();
        blocks.forEach(block => {
          const data = block.split("\n").find(line => line.startsWith("data: "));
          if (data) parseSseLine(data.slice(6), assistant, calls, chat, status);
        });
      }
      if (buffer.startsWith("data: ")) parseSseLine(buffer.slice(6), assistant, calls, chat, status);
      history.push({ role: "user", text: message }, { role: "model", text: assistant.textContent });
      history = history.slice(-40);
      sessionStorage.setItem("genie-history", JSON.stringify(history));
    } catch (error) {
      assistant.textContent += (assistant.textContent ? "\n\n" : "") + error.message;
    } finally {
      form.querySelector("button").disabled = false;
      field.focus();
    }
  });
}

function route() {
  const page = location.hash.replace(/^#\/?/, "") || (localStorage.getItem(tokenKey) ? "chat" : "login");
  if (page === "signup" || page === "login") authPage(page);
  else if (page === "profile") {
    if (!localStorage.getItem(tokenKey)) location.hash = "#/login";
    else profilePage();
  } else if (page === "chat") chatPage();
  else location.hash = localStorage.getItem(tokenKey) ? "#/chat" : "#/login";
}

window.addEventListener("hashchange", route);
route();
