"use strict";
// The signed-in home page. Loaded before app.js, which owns $, el, api, me and send.
const DIET_NAMES = { veg: "Vegetarian", jain: "Jain", eggetarian: "Eggetarian", nonveg: "Non-vegetarian" };

function openHome() {
  const hour = new Date().getHours(), part = hour < 5 ? "evening" : hour < 12 ? "morning" : hour < 17 ? "afternoon" : "evening";
  $("hello").textContent = `Good ${part}${me.name ? ", " + me.name : ""}`;
  const allergies = me.allergens.join(", ").replaceAll("_", " ") || "None";
  const rows = [["Diet", DIET_NAMES[me.diet]], ["Allergies", allergies + (me.allergens.length && me.severe_allergy ? " (severe)" : "")],
    ["Usual budget", `₹${me.budget}`], ["Deliver to", me.address]];
  $("facts").replaceChildren(...rows.flatMap(([name, value]) => [el("dt", name), el("dd", value)]));
  $("cuisines").replaceChildren();  // the address may have changed
  $("home-ideas").replaceChildren(...EXAMPLES.map((text) => press(text, () => askGenie(text))));
  loadPlaces().catch(() => $("places").replaceChildren(el("p", "The restaurants did not load. You can still ask Genie.", "small")));
  loadOrders().catch(() => {});
}

function press(text, action, cls = "") { const b = el("button", text, cls); b.type = "button"; b.onclick = action; return b; }

// Everything on this page that orders food goes through the chat, so there is one preview and one yes.
function askGenie(text) {
  location.hash = "chat";
  if ($("send").disabled) fill(text); else send(text);
}

// Plain search, no AI: the server leaves out closed places and every dish this person must not have.
async function loadPlaces(cuisine = "", page = 1) {
  const search = async (values) => (await api("/restaurants?" + new URLSearchParams(values))).json();
  const found = await search({ page, ...(cuisine && { cuisine }) });
  if (!$("cuisines").children.length) {
    const { cuisines_near_you: near } = await search({ max_price: 0 });  // a search that finds nothing answers with what is near
    $("cuisines").replaceChildren(...["", ...near].map((name) => {
      const button = press(name || "All", () => loadPlaces(name)); button.dataset.cuisine = name; return button;
    }));
  }
  document.querySelectorAll("#cuisines button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.cuisine === cuisine));
  const cards = found.restaurants.map((r) => {
    const card = el("article", "", "place"), dishes = el("ul");
    for (const d of r.matching_dishes.slice(0, 3)) {
      const row = el("li"), add = press("Add", () => askGenie(`Add one ${d.name}, ₹${d.price}, from ${r.name}`));
      add.setAttribute("aria-label", `Add ${d.name} from ${r.name}`);
      row.append(el("span", d.name), el("b", `₹${d.price}`), add); dishes.append(row);
    }
    card.append(el("h3", r.name), el("p", `${r.cuisine} · ★ ${r.rating} · ${r.eta_minutes} min`, "small"), dishes);
    return card;
  });
  $("more").hidden = !found.has_more; $("more").onclick = () => loadPlaces(cuisine, page + 1);
  if (page > 1) return $("places").append(...cards);
  $("places").replaceChildren(...(cards.length ? cards : [el("p", "Nothing here fits your diet and allergies right now.", "small")]));
}

async function loadOrders() {
  const orders = (await (await api("/orders")).json()).slice(0, 3);
  $("past").replaceChildren(...(orders.length ? orders.map((o) => {
    const row = el("article", "", "past"), what = o.items.map((i) => `${i.quantity} × ${i.name}`).join(", ");
    const status = el("span", STAGES[o.status] || "Cancelled", "status"); status.dataset.order = o.order_id;
    row.append(el("h3", o.restaurant), status, el("p", `${what} · ₹${o.total}`, "small"), press("Order again", () => askGenie(`Order again: ${what} from ${o.restaurant}`)));
    return row;
  }) : [el("p", "No orders yet. They will show here with their live status.", "small")]));
}
