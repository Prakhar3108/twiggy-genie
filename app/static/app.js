"use strict";
// Every string from the server goes in as text, never as HTML.
const $ = (id) => document.getElementById(id);
const el = (tag, text = "", cls = "") => { const n = document.createElement(tag); n.textContent = text; if (cls) n.className = cls; return n; };
let token = sessionStorage.getItem("token");
let thread = sessionStorage.getItem("thread");
let mode = "signup", options, me, tracking;

async function api(path, { method = "GET", body } = {}) {
  const reply = await fetch("/api" + path, {
    method, headers: { "Content-Type": "application/json", ...(token && { Authorization: "Bearer " + token }) },
    body: body && JSON.stringify(body),
  });
  if (reply.status === 401 && token) { signOut(); throw new Error("Please sign in again."); }
  if (!reply.ok) {
    const data = await reply.json().catch(() => ({}));
    const detail = data.error?.message || (Array.isArray(data.detail) ? data.detail.map((d) => d.msg || d).join(". ") : data.detail);
    throw new Error(detail || "Something went wrong. Try again.");
  }
  return reply;
}

// Reads a server-sent event stream. EventSource cannot send the Authorization header.
async function* events(reply) {
  const reader = reply.body.pipeThrough(new TextDecoderStream()).getReader();
  for (let buffer = ""; ;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const parts = buffer.split("\n\n");
    buffer = parts.pop();
    for (const part of parts) if (part.startsWith("data: ")) yield JSON.parse(part.slice(6));
  }
}

// --- Account ---
function fillAreas() { $("account-form").area.replaceChildren(...options.cities[$("account-form").city.value].map((a) => new Option(a))); }

const only = (id) => ["welcome", "account", "home", "shop"].forEach((name) => { $(name).hidden = name !== id; });

function show(which) {
  mode = which;
  const form = $("account-form"), profile = which !== "login", account = which !== "profile";
  only("account");
  $("profile-fields").hidden = !profile;
  for (const name of ["email", "password"]) { form[name].disabled = !account; form[name].parentElement.hidden = !account; }
  $("account-title").textContent = { signup: "Create your account", login: "Sign in", profile: "Your profile" }[which];
  $("account-submit").textContent = { signup: "Create account", login: "Sign in", profile: "Save profile" }[which];
  $("account-switch").textContent = { signup: "I already have an account", login: "Create an account", profile: "Back" }[which];
  $("account-error").textContent = "";
}

function welcome() { only("welcome"); }

// One tap makes a fresh throwaway account, so two visitors never share a cart.
const PERSONAS = [
  { name: "Nisha", label: "Vegetarian, no peanuts", city: "Bengaluru", diet: "veg", allergens: ["peanut"], budget: 500 },
  { name: "Harsh", label: "Jain", city: "Mumbai", diet: "jain", allergens: [], budget: 400 },
  { name: "Farah", label: "Eats meat, no shellfish", city: "Hyderabad", diet: "nonveg", allergens: ["shellfish"], budget: 3000 },
];
async function tryAs({ label, ...person }) {
  const { name, ...profile } = person;
  token = (await (await api("/eval/token", { method: "POST", body: profile })).json()).token;
  await api("/me", { method: "PUT", body: { ...person, area: options.cities[person.city][0] } });
  sessionStorage.setItem("token", token);
  await enter(true);
}
for (const p of PERSONAS) {
  const button = el("button", "", "persona"); button.type = "button";
  button.append(el("b", p.name), el("span", p.label), el("span", p.city));
  button.onclick = async () => {
    button.disabled = true; $("try-error").textContent = "";
    try { await tryAs(p); } catch (error) { token = null; $("try-error").textContent = error.message; }
    button.disabled = false;
  };
  $("personas").append(button);
}
$("go-login").onclick = () => show("login");
$("go-signup").onclick = () => show("signup");
$("account-switch").onclick = () => (mode === "profile" ? enter() : show(mode === "login" ? "signup" : "login"));
$("account-form").onsubmit = async (event) => {
  event.preventDefault();
  const f = event.target;
  const profile = {
    name: f.name.value, city: f.city.value, area: f.area.value, address: f.address.value, diet: f.diet.value, budget: Number(f.budget.value),
    severe_allergy: f.severe.checked,
    allergens: [...document.querySelectorAll("#allergens input:checked")].map((i) => i.value)
      .concat(f.other.value.split(",").map((s) => s.trim()).filter(Boolean)),
  };
  const login = { email: f.email.value, password: f.password.value };
  try {
    if (mode === "profile") await api("/me", { method: "PUT", body: profile });
    else {
      const reply = await api("/auth/" + mode, { method: "POST", body: mode === "login" ? login : { ...login, ...profile } });
      token = (await reply.json()).token;
      sessionStorage.setItem("token", token);
    }
    f.password.value = "";
    await enter(true);
  } catch (error) { $("account-error").textContent = error.message; }
};

function signOut() {
  stopListening(); hush();
  sessionStorage.clear(); token = thread = me = null; history.replaceState(null, "", "/"); tracking = null; clearInterval(watching);
  $("group").replaceChildren(); $("group-form").hidden = false;
  for (const id of ["log", "past", "places"]) $(id).replaceChildren();  // the next person must not see them
  show("login");
}

async function enter(fresh = false) {
  if (fresh) history.replaceState(null, "", "/");  // signing in starts at home; a reload stays where it was
  me = await (await api("/me")).json();
  $("who").textContent = `${me.diet}${me.allergens.length ? ", no " + me.allergens.join(", ").replaceAll("_", " ") : ""} · ${me.address}`;
  if (!$("log").children.length) greet();
  showCart(await (await api("/cart")).json());
  const [latest] = await (await api("/orders")).json();
  if (latest) track(latest);
  refreshGroup().catch(() => {});
  route();
}

// Home and chat are two addresses, so the Back button and a reload work as people expect.
function route() {
  if (!me || !token) return;
  if (location.hash === "#chat") { only("shop"); $("log").lastElementChild?.scrollIntoView({ block: "end" }); $("text").focus(); }
  else { stopListening(); hush(); only("home"); openHome(); scrollTo(0, 0); }
}
addEventListener("hashchange", route);
$("ask").onsubmit = (event) => { event.preventDefault(); const text = $("ask-text").value.trim(); $("ask-text").value = ""; if (text) askGenie(text); };
$("start-friends").onclick = () => {
  location.hash = "chat"; $("friends").open = true;
  if (!$("shop").classList.contains("side-open")) $("toggle-cart").click();
  setTimeout(() => $("group-form").title.focus());
};

// --- Chat ---
const EXAMPLES = ["Something spicy under ₹300", "Kuch halka khana hai, jaldi chahiye", "10 idli sambar for the office", "Order lunch with 3 friends"];
function greet() {
  say("genie", `Hi${me.name ? " " + me.name : ""}! What would you like to eat? You can write in English or Hinglish.`);
  const ideas = el("div", "", "ideas");
  for (const text of EXAMPLES) {
    const button = el("button", text); button.type = "button";
    button.onclick = () => { if (!$("send").disabled) send(text); };
    ideas.append(button);
  }
  $("log").append(ideas);
}

function say(who, text) {
  const node = el("div", text, "msg " + who);
  $("log").append(node); node.scrollIntoView({ block: "end" });
  return node;
}

function traceLine(e) {
  const args = Object.entries(e.arguments).filter(([, v]) => v !== null && v !== false && v !== "").map(([k, v]) => `${k.replaceAll("_", " ")}: ${Array.isArray(v) ? v.join(", ") : v}`).join("; ");
  return el("li", `${e.by === "app" ? "App" : "Genie"} → ${e.name.replaceAll("_", " ")}${args ? ` (${args})` : ""}: ${e.summary}`, e.ok ? "" : "refused");
}

// The order as a paper ticket. Everything on it comes from the server; the model wrote none of it.
function ticket(p) {
  const box = el("article", "", "ticket"), lines = el("ul", "", "lines"), total = el("p", "", "total"), checks = el("ul", "", "checks");
  const line = (what, price) => { const li = el("li"); li.append(el("span", what), el("b", `₹${price}`)); lines.append(li); };
  if (p.people?.length) for (const x of p.people) line(`${x.name}: ${x.dish}${x.confirmed ? " (confirmed)" : ""}`, x.price);
  else for (const i of p.items) line(`${i.quantity} × ${i.name}`, i.line_total);
  total.append(el("span", "Total"), el("b", `₹${p.total}`));
  for (const c of p.checks || []) checks.append(el("li", c));
  box.append(el("p", "Not ordered yet", "stamp"), el("h3", p.restaurant), ...(p.why ? [el("p", p.why, "small")] : []), lines, total,
    el("p", `About ${p.eta_minutes} min, to ${p.address}`, "small"), checks, ...p.warnings.map((w) => el("p", w, "warning")));
  return box;
}

// Only the newest question can be answered: every message removes the buttons of the one before.
function askYes(label) {
  const row = el("div", "", "answer"), yes = el("button", label, "primary"), no = el("button", "Not yet");
  yes.type = no.type = "button";
  yes.onclick = () => { if (!$("send").disabled) send("yes"); };
  no.onclick = () => { row.remove(); $("text").placeholder = "Tell me what to change"; $("text").focus(); };
  row.append(yes, no);
  return row;
}

function stampLast(order) {
  const stamp = [...document.querySelectorAll("#log .ticket .stamp")].pop();
  if (stamp) { stamp.textContent = `Ordered: ${order.order_id}`; stamp.classList.add("done"); }
}

async function send(text, aloud = false) {
  stopListening(); hush();
  document.querySelectorAll("#log .ideas, #log .answer").forEach((n) => n.remove());
  say("user", text);
  $("send").disabled = true;
  const trace = el("details", "", "trace"), list = el("ul"), title = el("summary", "Working…");
  trace.append(title, list); $("log").append(trace);
  const bubble = say("genie", "…");
  let streamed = "", steps = 0, preview;
  try {
    for await (const e of events(await api("/chat", { method: "POST", body: { text, thread_id: thread } }))) {
      if (e.type === "thread") sessionStorage.setItem("thread", (thread = e.thread_id));
      else if (e.type === "token") bubble.textContent = (streamed += e.text);
      else if (e.type === "tool_start") { title.textContent = e.name.replaceAll("_", " ") + "…"; streamed = ""; }
      else if (e.type === "tool_end") { list.append(traceLine(e)); steps++; }
      else if (e.type === "cart") showCart(e.cart);
      else if (e.type === "order") { track(e.order); stampLast(e.order); }
      else if (e.type === "group") showGroup(e.group);
      else if (e.type === "preview") preview = e.preview;
      else if (e.type === "done") {
        bubble.textContent = preview ? e.reply || "Here is your order." : e.message;
        const card = preview && ticket(preview);
        if (card) $("log").append(card);
        if (e.awaiting_yes) (card || $("log")).append(askYes(preview ? `Yes, order for ₹${preview.total}` : "Yes, I am sure"));
        title.textContent = `${steps} step${steps === 1 ? "" : "s"}, ${e.metrics.seconds}s`;
        if (!steps) trace.remove();
        if (aloud && !ears) speak(e.message);
      }
      $("log").lastElementChild.scrollIntoView({ block: "end" });
    }
  } catch (error) { bubble.textContent = error.message; trace.remove(); }
  $("send").disabled = false; $("text").focus();
}

// The box grows with the message. Enter sends, Shift+Enter starts a new line.
function fill(text) { $("text").value = text; fit(); }
function fit() {
  const box = $("text"); box.style.height = "auto";
  box.style.height = `${box.scrollHeight + box.offsetHeight - box.clientHeight}px`;
  box.scrollTop = box.scrollHeight;
}
$("text").addEventListener("input", fit);
$("text").onkeydown = (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault(); $("composer").requestSubmit();
};
$("composer").onsubmit = (event) => {
  event.preventDefault();
  const text = $("text").value.trim();
  if (!text || $("send").disabled) return;
  const aloud = byVoice; byVoice = false;
  fill(""); send(text, aloud);
};

// --- Cart and live order ---
function showCart(cart) {
  if (!cart.items.length) return $("cart").replaceChildren(el("p", "Empty. Ask Genie for something.", "small"));
  const list = el("ul", "", "lines"), total = el("p", "", "total");
  for (const i of cart.items) { const li = el("li"); li.append(el("span", `${i.quantity} × ${i.name}`), el("b", `₹${i.line_total}`)); list.append(li); }
  total.append(el("span", "Total"), el("b", `₹${cart.total}`));
  $("cart").replaceChildren(el("p", `${cart.restaurant.name}, about ${cart.eta_minutes} min`, "small"), list, total,
    ...(cart.over_budget ? [el("p", `Over your usual ₹${cart.budget}.`, "warning")] : []), ...cart.problems.map((p) => el("p", p, "refused")));
}

const STAGES = { PLACED: "Placed", ACCEPTED: "Accepted", PREPARING: "Cooking", OUT_FOR_DELIVERY: "On the way", DELIVERED: "Delivered" };
function progress(status) {
  if (!STAGES[status]) return el("p", "Cancelled", "refused");
  const list = el("ol", "", "stages"), at = Object.keys(STAGES).indexOf(status);
  Object.values(STAGES).forEach((name, i) => {
    const li = el("li", name, i <= at ? "reached" : "");
    if (i === at) li.setAttribute("aria-current", "step");
    list.append(li);
  });
  return list;
}

function showOrder(o) {
  const nodes = [el("p", `${o.restaurant}, ₹${o.total}`), el("p", o.order_id, "small"), progress(o.status)];
  if (o.eta_minutes) nodes.push(el("p", `About ${o.eta_minutes} min to go`));
  if (o.can_cancel) {
    const button = el("button", "Cancel order");
    button.onclick = async () => { button.disabled = true; try { track(await (await api(`/orders/${o.order_id}/cancel`, { method: "POST" })).json()); } catch (e) { button.replaceWith(el("p", e.message, "refused")); } };
    nodes.push(button);
  }
  $("order").replaceChildren(...nodes);
  const badge = document.querySelector(`[data-order="${o.order_id}"]`); if (badge) badge.textContent = STAGES[o.status] || "Cancelled";
}

async function track(order) {
  showOrder(order);
  if (tracking === order.order_id || ["DELIVERED", "CANCELLED"].includes(order.status)) return;
  tracking = order.order_id;
  let last = order.status;
  try {
    for await (const now of events(await api(`/orders/${order.order_id}/events`))) {
      if (tracking !== order.order_id) return;
      showOrder(now);
      if (now.status !== last) say("genie", `Order update: ${now.status.replaceAll("_", " ").toLowerCase()}.`);
      last = now.status;
    }
  } catch { /* the page shows the last known status; reloading resumes tracking */ }
  if (tracking === order.order_id) tracking = null;
}

// --- Group orders. The host only ever receives names and dishes. ---
let watching;
const link = (g) => location.origin + g.path;

function showGroup(g) {
  if (["collecting", "planned"].includes(g.status)) $("friends").open = true;
  $("group-form").hidden = !["ordered", "expired"].includes(g.status);
  const nodes = [el("p", g.title), el("p", link(g), "link-text")];
  const copy = el("button", "Copy link"); copy.type = "button";
  copy.onclick = async () => { await navigator.clipboard.writeText(link(g)); copy.textContent = "Copied"; };
  const people = el("ul", "", "people");
  for (const name of g.answered) people.append(el("li", `${name}: answered`, "in"));
  for (const name of g.waiting_for) people.append(el("li", `${name}: waiting`));
  nodes.push(copy, people.children.length ? people : el("p", "Nobody has answered yet.", "small"));
  if (["collecting", "planned"].includes(g.status)) {
    const button = el("button", "Find a place for everyone"); button.type = "button"; button.id = "plan"; button.className = "primary";
    button.onclick = () => planGroup({ start_over: false });
    nodes.push(button);
  }
  const old = $("plan-box"), box = old && old.dataset.group === g.group ? old : el("div");
  box.id = "plan-box"; box.dataset.group = g.group;
  if (g.status === "ordered" && g.order) { box.replaceChildren(el("p", `${g.order.order_id}: ${g.order.status.replaceAll("_", " ").toLowerCase()}`)); }
  $("group").replaceChildren(...nodes, box);
  clearInterval(watching);
  if (["collecting", "planned"].includes(g.status)) watching = setInterval(() => refreshGroup().catch(() => {}), 4000);
}

async function refreshGroup() {
  const latest = token && await (await api("/groups/latest")).json();
  if (latest) showGroup(latest);
}

async function planGroup(body) {
  const box = $("plan-box");
  box.replaceChildren(el("p", "Looking…"));
  try { showPlan(await (await api("/groups/plan", { method: "POST", body })).json()); }
  catch (error) { box.replaceChildren(el("p", error.message, "refused")); }
}

function showPlan(p, note) {
  const box = $("plan-box"), card = ticket(p), yes = el("button", `Yes, order for ₹${p.total}`, "primary"); yes.type = "button";
  yes.onclick = () => placeGroup(p, p.confirmation_id, yes);
  card.append(yes);
  box.replaceChildren(...(note ? [el("p", note, "refused")] : []), card);
  for (const other of p.other_places) {
    const button = el("button", `Or ${other.restaurant}: ₹${other.total}, ${other.eta_minutes} min`, "link"); button.type = "button";
    button.onclick = () => planGroup({ restaurant_id: other.restaurant_id });
    box.append(button);
  }
}

async function placeGroup(plan, id, button) {
  button.disabled = true;
  const reply = await fetch("/api/orders", { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + token }, body: JSON.stringify({ confirmation_id: id }) });
  const data = await reply.json(), code = data.error?.code;
  if (reply.ok) { track(data); $("plan-box").replaceChildren(el("p", `Ordered: ${data.order_id}`)); return refreshGroup(); }
  if (code === "SECOND_CONFIRMATION_REQUIRED") {
    button.textContent = `This is ₹${data.error.total}. Yes, I am sure`;
    button.onclick = () => placeGroup(plan, data.error.confirmation_id, button);
    button.disabled = false;
  } else if (code === "ORDER_CHANGED" || code === "CONFIRMATION_EXPIRED") {
    try { showPlan(await (await api("/groups/plan", { method: "POST", body: {} })).json(), `Not ordered. ${data.error.changes ? data.error.changes.join(", ") + "." : "The price check had expired."} Here is the current plan.`); }
    catch (error) { $("plan-box").replaceChildren(el("p", error.message, "refused")); }
  } else $("plan-box").replaceChildren(el("p", data.error?.message || "Something went wrong. Nothing was ordered.", "refused"));
}

$("group-form").onsubmit = async (event) => {
  event.preventDefault();
  const f = event.target;
  try {
    showGroup(await (await api("/groups", { method: "POST", body: {
      title: f.title.value, people: f.people.value.split(",").map((s) => s.trim()).filter(Boolean), host_eats: f.eats.checked,
      budget_per_person: Number(f.budget.value) || null, max_eta_minutes: Number(f.minutes.value) || null } })).json());
  } catch (error) { $("group").replaceChildren(el("p", error.message, "refused")); }
};

// --- Voice, where the browser supports it ---
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const QUIET_MS = 20_000;
const MIC_PROBLEMS = {
  "not-allowed": "The microphone is blocked. Allow it in the browser's address bar, then press Speak.",
  "audio-capture": "No microphone found. You can type instead.",
  network: "Speech needs an internet connection. You can type instead.",
};
let ears = null, byVoice = false, lastWords = 0;
if (Recognition) {
  $("mic").hidden = false;
  $("mic").onclick = () => { if (ears) return stopListening(); hush(); lastWords = Date.now(); listen(); };
  $("text").addEventListener("input", () => { if (ears) stopListening(); if (!$("text").value) byVoice = false; });  // typing takes over
}
// Words appear in the box while the user talks. Only Send sends them, so a pause to think is safe.
function listen() {
  const before = $("text").value.trim(), session = new Recognition();
  session.lang = "en-IN"; session.interimResults = true;
  session.continuous = !/Android/.test(navigator.userAgent);  // Android repeats words in continuous mode
  session.onresult = (e) => {
    if (ears !== session) return;  // already sent or stopped
    const words = [...e.results].map((r) => r[0].transcript.trim()).join(" ");
    fill(`${before} ${words}`.trim().slice(0, 1000));
    byVoice = true; lastWords = Date.now();
  };
  session.onerror = (e) => {
    if (ears === session && e.error !== "no-speech") stopListening(MIC_PROBLEMS[e.error] || "The microphone stopped. Press Speak to try again.");
  };
  session.onend = () => {  // browsers stop by themselves after a silence
    if (ears !== session) return;
    if (Date.now() - lastWords < QUIET_MS) listen();
    else stopListening("Microphone off, because it was quiet. Press Speak to go on.");
  };
  ears = session;
  $("mic").textContent = "Stop"; $("mic").setAttribute("aria-pressed", "true"); $("voice").classList.add("live");
  voiceNote("Listening. Pauses are fine. Press Send when you are done.");
  session.start();
}
function stopListening(note = "") {
  const session = ears; ears = null; session?.abort();
  $("mic").textContent = "Speak"; $("mic").setAttribute("aria-pressed", "false"); $("voice").classList.remove("live");
  voiceNote(note);
}
let reading;
function speak(text) {
  if (!window.speechSynthesis) return;
  const voice = new SpeechSynthesisUtterance(text.replaceAll("₹", "rupees ").replace(/[×•⚠*]/g, ""));
  voice.lang = "en-IN"; hush();
  voice.onstart = () => { reading = voice; voiceNote("Reading the reply aloud."); $("stop-reading").hidden = false; };
  voice.onend = voice.onerror = () => { if (reading === voice) hush(); };
  speechSynthesis.speak(voice);
}
// Genie must not talk over the user, or into the microphone.
function hush() {
  reading = null; voiceNote("");
  window.speechSynthesis?.cancel();
}
function voiceNote(text) { $("voice-note").textContent = text; $("voice").hidden = !text; $("stop-reading").hidden = true; }
$("stop-reading").onclick = hush;

// --- Header buttons and start ---
$("toggle-cart").onclick = () => {  // phones show one side at a time
  const open = $("shop").classList.toggle("side-open");
  $("toggle-cart").textContent = open ? "Back to chat" : "Cart and orders";
  $("toggle-cart").setAttribute("aria-expanded", open);
};
$("sign-out").onclick = () => { signOut(); welcome(); };
$("new-chat").onclick = () => { stopListening(); hush(); sessionStorage.removeItem("thread"); thread = null; $("log").replaceChildren(); greet(); };
$("edit-profile").onclick = () => {
  const f = $("account-form");
  show("profile");
  f.name.value = me.name; f.city.value = me.city; fillAreas(); f.diet.value = me.diet; f.budget.value = me.budget; f.severe.checked = me.severe_allergy;
  const area = options.cities[me.city].find((a) => me.address.includes(`${a}, ${me.city}`));
  if (area) { f.area.value = area; f.address.value = me.address.replace(`${area}, ${me.city}`, "").replace(/,\s*$/, ""); }
  document.querySelectorAll("#allergens input").forEach((i) => { i.checked = me.allergens.includes(i.value); });
  f.other.value = me.allergens.filter((a) => !options.allergens.includes(a)).join(", ");
};
$("copy-token").onclick = async (event) => {
  await navigator.clipboard.writeText(token);
  event.target.textContent = "Copied. Keep it private";
  setTimeout(() => { event.target.textContent = "Copy MCP token"; }, 2500);
};

(async () => {
  options = await (await api("/options")).json();
  $("account-form").city.replaceChildren(...Object.keys(options.cities).map((c) => new Option(c)));
  $("account-form").city.onchange = fillAreas; fillAreas();
  for (const a of options.allergens) {
    const label = el("label"), box = el("input"); box.type = "checkbox"; box.value = a;
    label.append(box, " " + a.replaceAll("_", " ")); $("allergens").append(label);
  }
  if (token) await enter().catch(() => show("login")); else welcome();
})();
