// Offline tests of the card helpers. Run with: node tests/test_card.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// A minimal stand-in for the DOM: just what the card uses, so drawing and clicks can be tested.
class FakeNode {
  constructor(tag = "") { this.tag = tag; this.children = []; this.listeners = {}; this.attributes = {}; this.style = {}; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  addEventListener(type, listener) { this.listeners[type] = listener; }
  setAttribute(name, value) { this.attributes[name] = value; }
  attachShadow() { return (this.shadowRoot = new FakeNode("shadow")); }
  dispatchEvent(event) { this.sent = event; }
  all(tag) { return this.children.flatMap((child) => [...(child.tag === tag ? [child] : []), ...child.all(tag)]); }
}
const registry = new Map();
globalThis.HTMLElement = FakeNode;
globalThis.document = {
  createElement: (tag) => (registry.has(tag) ? new (registry.get(tag))(tag) : new FakeNode(tag)),
  createElementNS: (namespace, tag) => new FakeNode(tag),
};
globalThis.customElements = { define: (name, type) => registry.set(name, type), get: (name) => registry.get(name) };
globalThis.window = globalThis;

const url = new URL("../custom_components/xiaomi_local_vacuum/frontend/xiaomi-local-vacuum-card.js", import.meta.url);
const source = readFileSync(url, "utf8");
// Loaded from text, because Node does not treat a plain .js file as a module here.
const card = await import(`data:text/javascript,${encodeURIComponent(source)}`);

const entry = (device_id, translation_key, platform = card.PLATFORM) => ({ device_id, translation_key, platform });
const hass = {
  locale: { language: "pt-PT" },
  entities: {
    "vacuum.robot": entry("a"),
    "image.mapa": entry("a", "map"),
    "sensor.bateria": entry("a"),
    "button.disabled": entry("a", "wash_mop"),
    "switch.other_device": entry("b", "child_lock"),
    "switch.other_platform": entry("a", "carpet_boost", "other"),
  },
  states: {
    "vacuum.robot": { attributes: {} },
    "image.mapa": { attributes: {} },
    "sensor.bateria": { attributes: { device_class: "battery" } },
    "switch.other_device": { attributes: {} },
    "switch.other_platform": { attributes: {} },
  },
};

assert.deepEqual(card.findEntities(hass, "vacuum.robot"), { map: "image.mapa", battery: "sensor.bateria" });
assert.deepEqual(card.findEntities(hass, "vacuum.unknown"), {});
assert.deepEqual(card.stubConfig(hass), { entity: "vacuum.robot" });
assert.equal(card.withDefaults({ show_map: false }).show_map, false);
assert.deepEqual(card.withDefaults({}).areas, []);
assert.equal(card.text(hass, "start"), "Iniciar");
assert.equal(card.text({ locale: { language: "de" } }, "start"), "Start");
for (const field of card.editorSchema()) assert.notEqual(card.text(hass, field.name), field.name, field.name);
// The rules that keep a card with full access harmless.
// The one allowed address is the XML name of SVG, which is never requested.
const code = source.replace(/\/\*[\s\S]*?\*\/|^\s*\/\/.*$/gm, "").replace('const SVG = "http://www.w3.org/2000/svg";', "");
for (const banned of [/innerHTML/, /\beval\b/, /new Function/, /\bfetch\(/, /XMLHttpRequest|WebSocket/, /https?:\/\//, /^import /m, /callWS|callApi/, /reset_/]) {
  assert.doesNotMatch(code, banned);
}
// Drawing and clicks. Room and entity names carry markup that must stay plain text.
const calls = [];
const add = (id, key, state, attributes = {}) => {
  hass.entities[id] = entry("a", key);
  hass.states[id] = { state, attributes: { friendly_name: `Robot ${id}`, ...attributes } };
};
hass.states["vacuum.robot"] = { state: "docked", attributes: {
  friendly_name: "Robot", fan_speed: "Strong", fan_speed_list: ["Silent", "Strong"] } };
add("image.mapa", "map", "2026-01-01T00:00:00", { entity_picture: "/api/image_proxy/image.mapa?token=t" });
add("switch.lock", "child_lock", "off");
add("select.modo", "cleaning_mode", "mopping", { options: ["sweeping", "mopping", "sweeping_and_mopping"] });
add("number.volume", "volume", "40");
add("button.dust", "empty_dust_bin", "unknown");
add("button.reset", "reset_filter", "unknown");
add("sensor.filter", "filter_life", "80", { friendly_name: "Robot <img onerror=x>" });
hass.devices = { a: { name: "Robot" } };
hass.areas = { kitchen: { name: "Cozinha" }, hall: { name: "<b>Hall</b>" } };
hass.callService = (...call) => { calls.push(call); return Promise.resolve(); };

const element = new (registry.get("xiaomi-local-vacuum-card"))();
assert.throws(() => element.setConfig({ entity: "light.x" }));
const draw = (config) => { element.setConfig({ entity: "vacuum.robot", ...config }); element.hass = hass; return element.shadowRoot; };
const label = (button) => button.all("span")[0]?.textContent;
const labels = (root) => root.all("button").map(label);
const find = (root, name) => root.all("button").find((button) => label(button) === name);
const texts = (root) => root.all("span").map((span) => span.textContent);
const press = (root, name) => find(root, name).listeners.click();

const everything = Object.fromEntries(Object.keys(card.OPTIONS).map((name) => [name, true]));
let root = draw({ ...everything, areas: ["kitchen", "hall", "deleted_area"] });
assert.equal(root.all("img").length, 1);
assert.match(root.all("img")[0].src, /token=t&state=2026/);
assert.ok(labels(root).includes("<b>Hall</b>"));
assert.ok(texts(root).includes("<img onerror=x>"));
assert.ok(labels(root).includes("button.dust"));
assert.ok(!labels(root).includes("button.reset"), "a counter reset must never be offered");
assert.equal(calls.length, 0, "drawing sends nothing");

press(root, "Iniciar");
assert.deepEqual(calls.pop(), ["vacuum", "start", { entity_id: "vacuum.robot" }]);

// The main button follows the robot: pause while it cleans, start otherwise.
assert.ok(!labels(root).includes("Pausar"));
hass.states["vacuum.robot"] = { ...hass.states["vacuum.robot"], state: "cleaning" };
element.hass = hass;
assert.ok(labels(element.shadowRoot).includes("Pausar") && !labels(element.shadowRoot).includes("Iniciar"));

// 2026-12-06: a model without pause, locate or return only gets the buttons it supports.
hass.states["vacuum.robot"] = { ...hass.states["vacuum.robot"], attributes: { ...hass.states["vacuum.robot"].attributes, supported_features: 8 } };
element.hass = hass;
assert.ok(!labels(element.shadowRoot).includes("Pausar"), "no pause on this model");
assert.ok(labels(element.shadowRoot).includes("Iniciar") && labels(element.shadowRoot).includes("Parar"));
assert.ok(!labels(element.shadowRoot).includes("Localizar") && !labels(element.shadowRoot).includes("Base"));
delete hass.states["vacuum.robot"].attributes.supported_features;
element.hass = hass;

// 2026-12-20: the cleaning mode is a row of choices that writes the select entity.
const modes = element.shadowRoot.all("div").find((node) => node.attributes?.["aria-label"] === "Modo de limpeza");
assert.deepEqual(modes.all("button").map(label), ["sweeping", "mopping", "sweeping_and_mopping"]);
assert.equal(modes.all("button").find((button) => label(button) === "mopping").attributes["aria-pressed"], "true");
modes.all("button")[0].listeners.click();
assert.deepEqual(calls.pop(), ["select", "select_option", { entity_id: "select.modo", option: "sweeping" }]);
// 2026-12-21: the water level sits under the mode, not in the settings, and is hidden when only vacuuming.
add("select.agua", "mop_water_level", "medium", { options: ["low", "medium", "high"] });
const water = (root) => root.all("div").find((node) => node.attributes?.["aria-label"] === "select.agua");
const section = (root, name) => root.all("div").find((node) => node.className === "section"
  && node.children[0]?.textContent === name);
root = draw({ ...everything });
assert.ok(water(section(root, "Modo de limpeza")), "water level under the cleaning mode");
assert.ok(!water(section(root, "Definições")), "not twice");
water(root).all("button")[2].listeners.click();
assert.deepEqual(calls.pop(), ["select", "select_option", { entity_id: "select.agua", option: "high" }]);
hass.states["select.modo"] = { ...hass.states["select.modo"], state: "sweeping" };
assert.ok(!water(draw({ ...everything })), "hidden when only vacuuming");
hass.states["select.modo"] = { ...hass.states["select.modo"], state: "unknown" };
assert.ok(water(draw({ ...everything })), "shown when the mode is unknown");
// With the cleaning mode hidden, the water level stays in the settings.
assert.ok(water(section(draw({ ...everything, show_cleaning_mode: false }), "Definições")));
hass.states["select.modo"] = { ...hass.states["select.modo"], state: "mopping" };
assert.ok(!draw({ show_cleaning_mode: false, show_settings: false }).all("button").some((b) => label(b) === "sweeping_and_mopping"),
  "the cleaning mode can be hidden");
draw({ ...everything, areas: ["kitchen", "hall", "deleted_area"] });
hass.states["vacuum.robot"] = { ...hass.states["vacuum.robot"], state: "cleaning" };
element.hass = hass;

press(element.shadowRoot, "Strong");
assert.deepEqual(calls.pop(), ["vacuum", "set_fan_speed", { entity_id: "vacuum.robot", fan_speed: "Strong" }]);
root = element.shadowRoot;

// Choosing rooms sends nothing until the clean button is pressed, which appears only then.
press(root, "Cozinha");
root = element.shadowRoot;
press(root, "<b>Hall</b>");
assert.equal(calls.length, 0);
assert.ok(!labels(element.shadowRoot).some((name) => name?.startsWith("Limpar sele")));
// 2026-11-30: Start cleans the chosen areas. The robot is cleaning above, so stop it first.
hass.states["vacuum.robot"] = { ...hass.states["vacuum.robot"], state: "docked" };
element.hass = hass;
press(element.shadowRoot, "Iniciar (2)");
assert.deepEqual(calls.pop(), ["vacuum", "clean_area", { entity_id: "vacuum.robot", cleaning_area_id: ["kitchen", "hall"] }]);

const box = element.shadowRoot.all("input").find((input) => input.type === "checkbox");
box.checked = true;
box.listeners.change();
assert.deepEqual(calls.pop(), ["switch", "turn_on", { entity_id: "switch.lock" }]);

// Rooms chosen by tapping the map.
const rooms = { "2": "Room 2", "7": "Kitchen" };
const showMap = (date) => {
  hass.states["image.mapa"] = { state: date, attributes: {
    entity_picture: "/api/image_proxy/image.mapa?token=t", rooms,
    room_shapes: { "2": "M0 0h2v2h-2z", "7": "M2 0h2v2h-2z" }, shape_size: [4, 2] } };
};
showMap("2026-01-02T00:00:00");
hass.states["vacuum.robot"] = { ...hass.states["vacuum.robot"], state: "docked" };
root = draw({});
const shapes = () => element.shadowRoot.all("path");
assert.equal(root.all("svg")[0].attributes.viewBox, "0 0 4 2");
assert.match(root.all("image")[0].attributes.href, /token=t&state=2026-01-02/);
assert.deepEqual(shapes().map((shape) => shape.attributes["aria-label"]), ["Divisão 2", "Kitchen"]);
shapes()[1].listeners.click();
shapes()[0].listeners.keydown({ key: "Enter", preventDefault() {} });
assert.deepEqual(shapes().map((shape) => shape.attributes["aria-pressed"]), ["true", "true"]);
assert.equal(calls.length, 0, "choosing rooms sends nothing");
assert.ok(!labels(element.shadowRoot).some((name) => name?.startsWith("Limpar sele")));
press(element.shadowRoot, "Iniciar (2)");
assert.deepEqual(calls.pop(), ["xiaomi_local_vacuum", "clean_rooms", { entity_id: "vacuum.robot", rooms: ["7", "2"] }]);
assert.deepEqual(shapes().map((shape) => shape.attributes["aria-pressed"]), ["false", "false"]);

// The numbered buttons are the same choice, and a new map drops it.
press(element.shadowRoot, "Divisão 2");
assert.equal(shapes()[0].attributes["aria-pressed"], "true");
showMap("2026-01-03T00:00:00");
element.hass = hass;
assert.equal(shapes()[0].attributes["aria-pressed"], "false");
press(element.shadowRoot, "Iniciar");
assert.deepEqual(calls.pop(), ["vacuum", "start", { entity_id: "vacuum.robot" }], "nothing chosen: a normal start");

// A second tap removes the room, and a map that disappears drops the choice.
shapes()[0].listeners.click();
shapes()[0].listeners.click();
assert.ok(labels(element.shadowRoot).includes("Iniciar"));
shapes()[0].listeners.click();
const mapState = hass.states["image.mapa"];
hass.states["image.mapa"] = { ...mapState, state: "unavailable" };
element.hass = hass;
press(element.shadowRoot, "Iniciar");
assert.deepEqual(calls.pop()[1], "start");
hass.states["image.mapa"] = { ...mapState };
element.hass = hass;

// Without the controls the map has no button of its own, and says what is missing.
draw({ show_controls: false });
shapes()[1].listeners.click();
assert.ok(!labels(element.shadowRoot).some((name) => name?.startsWith("Limpar") || name?.startsWith("Iniciar")));
assert.ok(element.shadowRoot.all("div").some((node) => node.textContent === card.text(hass, "controls_needed")));

// Areas and rooms on the map are one choice at a time.
draw({ areas: ["kitchen"] });
shapes()[1].listeners.click();
press(element.shadowRoot, "Cozinha");
assert.equal(shapes()[1].attributes["aria-pressed"], "false");
shapes()[1].listeners.click();
press(element.shadowRoot, "Iniciar (1)");
assert.deepEqual(calls.pop()[1], "clean_rooms");

// 2026-11-30: without the room buttons, the map alone is enough to choose and clean.
root = draw({ show_room_buttons: false });
assert.ok(!labels(element.shadowRoot).includes("Divisão 2"));
assert.ok(!root.all("div").some((node) => node.className === "chips"));
shapes()[1].listeners.click();
press(element.shadowRoot, "Iniciar (1)");
assert.deepEqual(calls.pop(), ["xiaomi_local_vacuum", "clean_rooms", { entity_id: "vacuum.robot", rooms: ["7"] }]);

// 2026-11-30: drawing a zone. The fake screen is twice the picture and shifted by (10, 20).
const mapAttributes = hass.states["image.mapa"].attributes;
mapAttributes.shape_size = [40, 20];
mapAttributes.zone_min_size = 3;
showMapZone();
function showMapZone() {
  hass.states["image.mapa"] = { ...hass.states["image.mapa"], attributes: { ...mapAttributes } };
}
const drawingNow = () => {
  const node = element.shadowRoot.all("svg")[0];
  node.getScreenCTM = () => ({ inverse: () => ({ a: 0.5, b: 0, c: 0, d: 0.5, e: -5, f: -10 }) });
  return node;
};
const at = (x, y) => ({ clientX: 10 + 2 * x, clientY: 20 + 2 * y, pointerId: 0, button: 0, preventDefault() {} });
const drag = (from, to) => {
  const node = drawingNow();
  node.listeners.pointerdown(at(...from));
  node.listeners.pointermove(at(...to));
  node.listeners.pointerup(at(...to));
};
root = draw({ title: "zones" });
press(element.shadowRoot, "Zona");
assert.equal(shapes().length, 0, "rooms cannot be tapped while drawing");
assert.equal(drawingNow().attributes.class, "drawing");

// Drawn from the bottom right corner, and partly outside the picture.
drag([30, 15], [-8, 5]);
assert.equal(calls.length, 0, "drawing sends nothing");
const rect = element.shadowRoot.all("rect")[0].attributes;
assert.deepEqual([rect.x, rect.y, rect.width, rect.height].map(Number), [0, 5, 30, 10]);
press(element.shadowRoot, "Iniciar");
assert.deepEqual(calls.pop(), ["xiaomi_local_vacuum", "clean_zone",
  { entity_id: "vacuum.robot", zone: [0, 5, 30, 15], map_date: "2026-01-03T00:00:00" }]);
assert.equal(element.shadowRoot.all("rect").length, 0);

// Too small, cancelled by the browser, or erased: there is nothing to clean.
const canClean = () => element.shadowRoot.all("div").some(
  (node) => node.textContent === card.text(hass, "zone_ready"));
drag([5, 5], [7, 15]);
assert.ok(!canClean());
let node = drawingNow();
node.listeners.pointerdown(at(1, 1));
node.listeners.pointermove(at(20, 15));
node.listeners.pointercancel(at(20, 15));
assert.ok(!canClean());
drag([5, 5], [20, 15]);
assert.ok(canClean());
drag([8, 8], [8, 8]); // a tap erases
assert.ok(!canClean());

// An update that arrives while drawing waits for the finger to be lifted.
node = drawingNow();
node.listeners.pointerdown(at(5, 5));
const during = element.shadowRoot.children[1];
hass.states["vacuum.robot"] = { ...hass.states["vacuum.robot"] };
element.hass = hass;
assert.equal(element.shadowRoot.children[1], during);
node.listeners.pointermove(at(20, 15));
node.listeners.pointerup(at(20, 15));
assert.ok(canClean());

// A new map drops the zone.
hass.states["image.mapa"] = { ...hass.states["image.mapa"], state: "2026-01-04T00:00:00" };
element.hass = hass;
assert.ok(!canClean());
assert.equal(calls.length, 0);
drag([5, 5], [20, 15]);
press(element.shadowRoot, "Divisões");
assert.equal(shapes().length, 2);
press(element.shadowRoot, "Iniciar");
assert.deepEqual(calls.pop()[1], "start", "a zone that is no longer on screen is not cleaned");

// 2026-12-01: room names are written over the picture, as plain text.
hass.states["image.mapa"] = { ...hass.states["image.mapa"], attributes: {
  ...hass.states["image.mapa"].attributes, rooms: { "2": "Room 2", "7": "<b>Salão</b>" },
  room_labels: { "7": [30, 10], "99": [1, 1] } } };
element.hass = hass;
const written = element.shadowRoot.all("text");
assert.deepEqual(written.map((node) => [node.textContent, node.attributes.x, node.attributes.y]), [["<b>Salão</b>", 30, 10]]);
assert.equal(written[0].attributes["font-size"], 10);
press(element.shadowRoot, "Zona");
assert.equal(element.shadowRoot.all("text").length, 1, "names show while drawing a zone");
press(element.shadowRoot, "Divisões");

// Zoom has no buttons on the map. The picture is 40 x 20.
const viewBox = () => element.shadowRoot.all("svg")[0].attributes.viewBox;
assert.equal(viewBox(), "0 0 40 20");
assert.ok(!element.shadowRoot.all("button").some((node) => node.attributes["aria-label"]?.startsWith("Aproximar")));

// A fake screen that follows the zoom: one unit of the whole picture is two screen pixels.
const follow = () => {
  const node = element.shadowRoot.all("svg")[0];
  node.getScreenCTM = () => ({ inverse: () => {
    const [x, y, wide] = node.attributes.viewBox.split(" ").map(Number);
    const step = wide / 80;
    return { a: step, b: 0, c: 0, d: step, e: x, f: y };
  } });
  return node;
};
const finger = (id, x, y) => ({ clientX: x, clientY: y, pointerId: id, button: 0, preventDefault() {} });

// Two fingers moving apart zoom in, and the end of a pinch does not choose a room.
node = follow();
node.listeners.pointerdown(finger(1, 30, 20));
node.listeners.pointerdown(finger(2, 50, 20));
node.listeners.pointermove(finger(1, 20, 20));
node.listeners.pointermove(finger(2, 60, 20));
assert.equal(Number(node.attributes.viewBox.split(" ")[2]), 20);
node.listeners.pointerup(finger(1, 20, 20));
node.listeners.pointerup(finger(2, 60, 20));
shapes()[0].listeners.click();
assert.equal(shapes()[0].attributes["aria-pressed"], "false");

// One finger moves a zoomed map, never past its edge. A small wobble is still a tap.
node = follow();
node.listeners.pointerdown(finger(1, 40, 20));
node.listeners.pointermove(finger(1, 42, 21));
node.listeners.pointerup(finger(1, 42, 21));
shapes()[0].listeners.click();
assert.equal(shapes()[0].attributes["aria-pressed"], "true");
node = follow();
node.listeners.pointerdown(finger(1, 40, 20));
node.listeners.pointermove(finger(1, 400, 300));
assert.match(node.attributes.viewBox, /^0 0 /);
node.listeners.lostpointercapture({ ...finger(1, 400, 300), target: {} }); // from a room, ignored
node.listeners.pointermove(finger(1, -400, -300));
assert.equal(node.attributes.viewBox, "20 10 20 10");
node.listeners.pointerup(finger(1, -400, -300));
shapes()[1].listeners.click();
assert.equal(shapes()[1].attributes["aria-pressed"], "false", "the end of a move is not a tap");

// 2026-11-30: the plain wheel zooms. With nothing left to zoom, the page can scroll on.
node = follow();
let prevented = 0;
const wheel = (deltaY, more = {}) => ({ deltaY, deltaMode: 0, ctrlKey: false, clientX: 40, clientY: 20,
  preventDefault() { prevented += 1; }, ...more });
const wide = () => Number(viewBox().split(" ")[2]);
node.listeners.wheel(wheel(3000));
assert.deepEqual([viewBox(), prevented], ["0 0 40 20", 1]);
assert.equal(element.shadowRoot.all("svg")[0], node, "the wheel does not rebuild the map");
node.listeners.wheel(wheel(100));
assert.equal(prevented, 1, "zoomed out: the page scrolls");
node.listeners.wheel(wheel(-100));
assert.ok(wide() < 30 && wide() > 28, viewBox());
const zoomed = viewBox();
element.hass = { ...hass };
assert.equal(viewBox(), zoomed, "an update keeps the zoom");
node = follow();
node.listeners.wheel(wheel(-3000));
assert.equal(wide(), 10);
node.listeners.wheel(wheel(-100));
assert.equal(prevented, 3, "fully zoomed in: the page scrolls");
node.listeners.wheel(wheel(100, { ctrlKey: true }));
node.listeners.wheel(wheel(3, { deltaMode: 1 }));
assert.equal(prevented, 5);
assert.ok(wide() > 27, viewBox());
node.listeners.wheel(wheel(3000));
node.listeners.wheel(wheel(100, { ctrlKey: true }));
assert.equal(prevented, 7, "a pinch never zooms the whole page");

// In zone mode a second finger turns the drawing into a pinch: no zone is left behind.
press(element.shadowRoot, "Zona");
node = follow();
node.listeners.pointerdown(finger(1, 10, 10));
node.listeners.pointermove(finger(1, 30, 30));
node.listeners.pointerdown(finger(2, 50, 30));
node.listeners.pointermove(finger(2, 70, 30));
node.listeners.pointerup(finger(1, 30, 30));
node.listeners.pointerup(finger(2, 70, 30));
assert.ok(!canClean());
assert.notEqual(viewBox(), "0 0 40 20");
assert.equal(calls.length, 0, "zoom and moves send nothing");

// With room choosing off, the zone is the only mode, so there is no switch between them.
root = draw({ select_on_map: false });
assert.equal(drawingNow().attributes.class, "drawing");
assert.ok(!labels(element.shadowRoot).includes("Divisões"));
delete hass.states["image.mapa"].attributes.zone_min_size;

// With choosing switched off the map can still be zoomed.
assert.deepEqual([draw({ select_on_map: false }).all("svg").length, element.shadowRoot.all("path").length], [1, 0]);
// A map saved before shapes existed is just a picture.
delete hass.states["image.mapa"].attributes.room_shapes;
delete hass.states["image.mapa"].attributes.shape_size;
assert.equal(draw({ title: "x" }).all("img").length, 1);

// Consumables draw a bar with the remaining life.
const bars = draw({ show_consumables: true }).all("div").filter((node) => node.className?.startsWith("fill"));
assert.deepEqual(bars.map((bar) => [bar.className, bar.style.width]), [["fill", "80%"]]);

// Every section can be hidden.
root = draw(Object.fromEntries(Object.keys(card.OPTIONS).map((name) => [name, false])));
for (const tag of ["button", "img", "select", "input", "span"]) assert.equal(root.all(tag).length, 0, tag);

// An unchanged state does not rebuild the card.
const before = element.shadowRoot.children[1];
element.hass = hass;
assert.equal(element.shadowRoot.children[1], before);

// The editor passes the form values on as the new configuration.
const editor = new (registry.get("xiaomi-local-vacuum-card-editor"))();
globalThis.CustomEvent = class { constructor(type, init) { this.type = type; this.detail = init.detail; } };
editor.setConfig({ entity: "vacuum.robot" });
editor.hass = hass;
const form = editor.children[0];
assert.equal(form.tag, "ha-form");
form.listeners["value-changed"]({ stopPropagation() {}, detail: { value: { entity: "vacuum.robot", show_map: false } } });
assert.deepEqual([editor.sent.type, editor.sent.detail.config.show_map], ["config-changed", false]);

console.log("card tests passed");
