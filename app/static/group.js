"use strict";
// The guest's page. The key that lets someone change their answer stays in their own browser.
const $ = (id) => document.getElementById(id);
const el = (tag, text = "", cls = "") => { const n = document.createElement(tag); n.textContent = text; if (cls) n.className = cls; return n; };
const code = location.pathname.split("/").filter(Boolean).pop(), form = $("answer");
let key = localStorage.getItem("group-" + code), editing = false, shown = "";

async function call(path = "", method = "GET", body) {
  const reply = await fetch(`/api/g/${code}${path}`, { method, body: body && JSON.stringify(body),
    headers: { "Content-Type": "application/json", ...(key && { "X-Guest-Key": key }) } });
  const data = await reply.json();
  if (!reply.ok) throw Object.assign(new Error(data.error?.message || "Please check your answers and try again."), { code: data.error?.code });
  return data;
}

function show(view) {
  $("title").textContent = view.title;
  const open = ["collecting", "planned"].includes(view.status);
  $("intro").textContent = !open && !view.me ? "" : view.me ? `${view.answered.length} answered: ${view.answered.join(", ")}`
    : `${view.host} is ordering food for everyone. Say what you can eat, and we will find one place that works for the whole group.`;
  $("names").replaceChildren(...view.names.map((n) => new Option(n)));
  form.hidden = !open || Boolean(view.me && !editing);
  $("mine").hidden = !view.me && open;
  if (!open && !view.me) return $("mine").replaceChildren(el("p", view.status === "ordered" ? "This group has already ordered." : "This link has expired."));
  if (!view.me || JSON.stringify(view) === shown) return;
  shown = JSON.stringify(view);
  const nodes = [el("p", `Thanks, ${view.me.name}.`)];
  if (view.me.needs) {
    const n = view.me.needs, no = n.allergens.map((a) => a.replaceAll("_", " ")).join(", ");
    nodes.push(el("p", `We noted: ${{ veg: "vegetarian", jain: "Jain", eggetarian: "vegetarian and egg", nonveg: "eats everything" }[n.diet]}${no ? `, no ${no}` : ""}${no && n.severe ? ", severe" : ""}.`));
  } else if (view.order) nodes.push(el("p", "Your answers have been erased."));
  if (view.me.warning) nodes.push(el("p", view.me.warning, "refused"));
  if (view.my_dish) {
    const d = view.my_dish;
    const card = el("article", "", "ticket"), share = el("p", "", "total");
    share.append(el("span", "Your share"), el("b", `₹${d.price}`));
    card.append(el("p", view.status === "ordered" ? "Ordered" : "Not ordered yet", view.status === "ordered" ? "stamp done" : "stamp"),
      el("h3", d.name), el("p", d.restaurant, "small"), share);
    nodes.push(card, el("p", d.declared_allergens.length ? `The restaurant declares: ${d.declared_allergens.join(", ").replaceAll("_", " ")}.` : "The restaurant declares no common allergens."));
    if (view.me.needs?.allergens.length) nodes.push(el("p", "We only know what restaurants declare. If your allergy is serious, call them before you eat."));
    if (view.status === "planned" && !d.confirmed) {
      const fine = el("button", "This is fine for me", "primary"); fine.type = "button";
      fine.onclick = () => act(() => call("/confirm", "POST", { dish_id: d.dish_id }));
      nodes.push(fine);
    } else if (view.status === "planned") nodes.push(el("p", "You confirmed this dish."));
  }
  else if (open) nodes.push(el("p", "Waiting for the host to find a place."));
  if (view.order) nodes.push(el("p", `The order is ${view.order.status.replaceAll("_", " ").toLowerCase()}${view.order.eta_minutes ? `, about ${view.order.eta_minutes} min to go` : ""}.`));
  if (view.swaps?.length) {
    const pick = el("select"); pick.setAttribute("aria-label", "Other dishes that suit you");
    pick.append(new Option("Prefer something else?", ""), ...view.swaps.map((d) => new Option(`${d.name}, ₹${d.price}, spice ${d.spice_level}/5`, d.dish_id)));
    pick.onchange = () => pick.value && act(() => call("/swap", "POST", { dish_id: pick.value }));
    nodes.push(pick);
  }
  if (open) {
    const change = el("button", "Change my answers"); change.type = "button";
    change.onclick = () => { editing = true; fill(view.me); show(view); };
    nodes.push(change);
  }
  $("mine").replaceChildren(...nodes);
}

function fill(me) {
  $("name-row").hidden = true; form.elements.name.required = false;
  form.diet.value = me.needs.diet; form.severe.checked = me.needs.severe; form.wants.value = me.needs.wants; form.spice.value = me.needs.max_spice ?? "";
  const boxes = [...document.querySelectorAll("#allergens input")];
  boxes.forEach((b) => { b.checked = me.needs.allergens.includes(b.value); });
  form.other.value = me.needs.allergens.filter((a) => !boxes.some((b) => b.value === a)).join(", ");
}

async function act(action) {
  $("error").textContent = "";
  try { const view = await action(); if (view.key) localStorage.setItem("group-" + code, (key = view.key)); editing = false; shown = ""; show(view); }
  catch (error) { (form.hidden ? $("intro") : $("error")).textContent = error.message; }
}

form.onsubmit = (event) => {
  event.preventDefault();
  const body = { diet: form.diet.value, severe: form.severe.checked, wants: form.wants.value, max_spice: form.spice.value === "" ? null : Number(form.spice.value),
    allergens: [...document.querySelectorAll("#allergens input:checked")].map((b) => b.value).concat(form.other.value.split(",").map((s) => s.trim()).filter(Boolean)) };
  act(() => (editing ? call("/me", "PUT", body) : call("/join", "POST", { ...body, name: form.elements.name.value })));
};

(async () => {
  const options = await (await fetch("/api/options")).json();
  for (const a of options.allergens) {
    const label = el("label"), box = el("input"); box.type = "checkbox"; box.value = a;
    label.append(box, " " + a.replaceAll("_", " ")); $("allergens").append(label);
  }
  const refresh = async () => {
    try { show(await call()); }
    catch (error) { $("intro").textContent = error.message + (error.code === "NOT_FOUND" ? " Ask the person who sent it for a new one." : ""); }
  };
  await refresh();
  setInterval(() => { if (!editing && !document.hidden && key) refresh(); }, 4000);
})();
