/*
 * Dashboard card for the Xiaomi Local Vacuum integration.
 *
 * It runs with the signed-in user's access to Home Assistant, so it is kept small on purpose:
 * one file, no dependencies, no build step, no network requests of its own and no eval.
 * Text is only ever set with textContent, because room and entity names are not trusted.
 * It reads hass.states and hass.entities and sends commands with hass.callService.
 */

export const PLATFORM = "xiaomi_local_vacuum";
// An XML name, not an address: nothing is requested from it.
const SVG = "http://www.w3.org/2000/svg";
const CARD = "xiaomi-local-vacuum-card";
const EDITOR = `${CARD}-editor`;

// Editor option and its default.
export const OPTIONS = {
  show_status: true,
  show_map: true,
  select_on_map: true,
  // 2026-11-30: the room buttons can be hidden, leaving only the map to tap.
  show_room_buttons: true,
  // 2026-11-30: draw a rectangle on the map and clean only that.
  draw_zone: true,
  show_controls: true,
  show_fan_speed: true,
  // 2026-12-20: vacuum only, mop only or both. Only robots with the cleaning mode entity show it.
  show_cleaning_mode: true,
  show_cleaning_stats: true,
  show_settings: false,
  show_station: false,
  show_consumables: false,
};

// Entity roles are translation keys, which stay the same in every language.
const STATS = ["cleaning_time", "cleaned_area", "charging_state", "dry_left_time", "water_tank"];
const SWITCHES = ["do_not_disturb", "child_lock", "carpet_boost", "resume_cleaning"];
const STATION = ["empty_dust_bin", "wash_mop", "start_drying", "stop_drying"];
// Consumable counter resets cannot be undone, so the card has no way to press them.
const CONSUMABLES = ["main_brush_life", "side_brush_life", "filter_life", "mop_life"];

const TEXT = {
  en: {
    show_status: "State and battery", show_map: "Map", show_controls: "Controls",
    select_on_map: "Choose rooms on the map", show_room_buttons: "Room name buttons", room: "Room",
    tap_hint: "Tap the rooms you want to clean.",
    draw_zone: "Draw a zone on the map", map_mode: "Map mode", rooms_mode: "Rooms", zone_mode: "Zone",
    zone_hint: "Drag on the map to draw the zone.", zone_small: "The zone is too small. Draw a bigger one.",
    rooms_ready: "Rooms chosen: {count}. Press Start to clean them. Tap a room again to remove it.",
    zone_ready: "Press Start to clean the zone. Tap the map to erase it.",
    controls_needed: "Turn on Controls in the card editor to start cleaning.",
    show_fan_speed: "Suction level", show_cleaning_mode: "Cleaning mode", show_cleaning_stats: "Cleaning information",
    show_settings: "Settings", show_station: "Dock station", show_consumables: "Consumables",
    entity: "Vacuum", title: "Title", areas: "Areas that can be cleaned from the card",
    start: "Start", pause: "Pause", stop: "Stop", return_to_base: "Dock", locate: "Locate",
    rooms: "Clean areas", fan: "Suction",
    missing: "Vacuum entity not found", no_map: "The map is not available yet",
    area_hint: "Each area must be linked to rooms in the vacuum's details window.",
  },
  pt: {
    show_status: "Estado e bateria", show_map: "Mapa", show_controls: "Controlos",
    select_on_map: "Escolher divisões no mapa", show_room_buttons: "Botões com os nomes das divisões", room: "Divisão",
    tap_hint: "Toque nas divisões que quer limpar.",
    draw_zone: "Desenhar uma zona no mapa", map_mode: "Modo do mapa", rooms_mode: "Divisões", zone_mode: "Zona",
    zone_hint: "Arraste no mapa para desenhar a zona.", zone_small: "A zona é demasiado pequena. Desenhe uma maior.",
    rooms_ready: "Divisões escolhidas: {count}. Carregue em Iniciar para as limpar. Toque outra vez para retirar.",
    zone_ready: "Carregue em Iniciar para limpar a zona. Toque no mapa para a apagar.",
    controls_needed: "Ligue os Controlos no editor do card para iniciar a limpeza.",
    show_fan_speed: "Potência de aspiração", show_cleaning_mode: "Modo de limpeza",
    show_cleaning_stats: "Informação da limpeza",
    show_settings: "Definições", show_station: "Base", show_consumables: "Consumíveis",
    entity: "Aspirador", title: "Título", areas: "Áreas que se podem limpar a partir do card",
    start: "Iniciar", pause: "Pausar", stop: "Parar", return_to_base: "Base", locate: "Localizar",
    rooms: "Limpar áreas", fan: "Potência",
    missing: "Entidade do aspirador não encontrada", no_map: "O mapa ainda não está disponível",
    area_hint: "Cada área tem de estar ligada a divisões na janela de detalhes do aspirador.",
  },
};

export function text(hass, key) {
  const language = (hass?.locale?.language || hass?.language || "en").slice(0, 2);
  return (TEXT[language] || TEXT.en)[key] ?? key;
}

/** Entities of the same device as the vacuum, by role. Disabled ones are left out. */
export function findEntities(hass, vacuumId) {
  const found = {};
  const device = hass.entities?.[vacuumId]?.device_id;
  if (!device) return found;
  for (const [id, entry] of Object.entries(hass.entities)) {
    if (entry.device_id !== device || entry.platform !== PLATFORM || !hass.states[id]) continue;
    // The battery sensor takes its name from its device class and has no translation key.
    const role = entry.translation_key
      || (hass.states[id].attributes.device_class === "battery" ? "battery" : null);
    if (role) found[role] = id;
  }
  return found;
}

export function stubConfig(hass) {
  const vacuum = Object.keys(hass?.entities || {}).find(
    (id) => id.startsWith("vacuum.") && hass.entities[id].platform === PLATFORM,
  );
  return { entity: vacuum || "" };
}

export function withDefaults(config) {
  return { ...OPTIONS, areas: [], ...config };
}

function element(tag, properties = {}, children = []) {
  const node = document.createElement(tag);
  Object.assign(node, properties);
  node.append(...children.filter(Boolean));
  return node;
}

// Layout only. Every color, font and radius comes from the user's theme.
const STYLE = `
  ha-card { display: flex; flex-direction: column; gap: 20px; padding: 20px; }
  .header { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
  .title { font-size: 1.35em; font-weight: 600; letter-spacing: -0.01em; line-height: 1.2; }
  .subtitle, .hint, .label { color: var(--secondary-text-color); font-size: 0.9em; }
  .subtitle { margin-top: 2px; }
  .badge { display: flex; align-items: center; gap: 4px; white-space: nowrap; font-weight: 500;
    padding: 4px 10px; border-radius: 999px; background: var(--secondary-background-color); }
  .badge ha-icon { --mdc-icon-size: 18px; }
  .map { display: block; width: 100%; max-height: 420px; object-fit: contain; padding: 8px; box-sizing: border-box;
    border-radius: var(--ha-card-border-radius, 12px); background: var(--secondary-background-color); }
  button { font: inherit; color: var(--primary-text-color); background: var(--secondary-background-color);
    border: 0; cursor: pointer; }
  button:focus-visible, input:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  button:disabled, input:disabled { opacity: 0.4; cursor: default; }
  .controls { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
  .action { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px;
    min-height: 68px; padding: 10px 4px; font-size: 0.85em; border-radius: var(--ha-card-border-radius, 12px); }
  /* 2026-12-06 (Paulo Cação, paulo.cacao@lcs.valantic.com): neutral, Apple-like accent for selected choices and the main
     button. It follows the theme text colour (white on dark themes, black on light ones) instead of the theme blue.
     Set --xlv-accent and --xlv-on-accent on the card to change it. Map zone and room shapes keep the theme colour. */
  ha-card { --xlv-accent: var(--primary-text-color); --xlv-on-accent: var(--primary-background-color, #111114); }
  button.primary { background: var(--xlv-accent); color: var(--xlv-on-accent); }
  .section { display: flex; flex-direction: column; gap: 8px; }
  .heading { font-size: 1.05em; font-weight: 600; }
  .segmented { display: flex; padding: 2px; gap: 2px; border-radius: 10px; background: var(--secondary-background-color); }
  .segmented button { flex: 1; min-width: 0; padding: 7px 4px; font-size: 0.85em; border-radius: 8px; background: transparent; }
  /* 2026-12-06 (Paulo Cação, paulo.cacao@lcs.valantic.com): the selected segment was hard to tell from the others on
     dark themes. It now uses the primary colour, and the map clips its picture to the rounded frame. */
  .segmented button[aria-pressed="true"] { background: var(--xlv-accent); color: var(--xlv-on-accent);
    font-weight: 600; box-shadow: 0 1px 3px rgba(0, 0, 0, 0.18); }
  .segmented button[aria-pressed="false"] { opacity: 0.7; }
  .map { overflow: hidden; }
  .map svg { border-radius: calc(var(--ha-card-border-radius, 12px) - 4px); }
  .map svg { display: block; width: 100%; max-height: 400px; }
  .shape { fill: var(--primary-color); fill-opacity: 0; stroke: none; pointer-events: all; cursor: pointer; }
  .shape[aria-pressed="true"] { fill-opacity: 0.55; }
  .shape:focus-visible { outline: none; fill-opacity: 0.3; }
  /* One finger still scrolls the page, two fingers zoom the map. */
  .map svg { touch-action: pan-y; user-select: none; }
  /* Zoomed in, a finger moves the map. In zone mode it draws on it. */
  .map svg.zoomed { touch-action: none; cursor: grab; }
  .map svg.drawing { touch-action: none; cursor: crosshair; }
  /* The picture always has light colors, so the names do not follow the theme. */
  .name { fill: black; stroke: white; stroke-width: 1.5; paint-order: stroke; font-weight: 600;
    text-anchor: middle; dominant-baseline: central; pointer-events: none; }
  .zone { fill: var(--primary-color); fill-opacity: 0.35; stroke: var(--primary-color); stroke-width: 2;
    vector-effect: non-scaling-stroke; pointer-events: none; }
  .chips { display: flex; flex-wrap: wrap; gap: 8px; }
  .chips button { padding: 8px 14px; border-radius: 999px; }
  .chips button[aria-pressed="true"] { background: var(--xlv-accent); color: var(--xlv-on-accent); }
  .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 8px; }
  .tile { display: flex; flex-direction: column; gap: 4px; padding: 12px;
    border-radius: var(--ha-card-border-radius, 12px); background: var(--secondary-background-color); }
  .tile .value { font-size: 1.2em; font-weight: 600; }
  .group { border-radius: var(--ha-card-border-radius, 12px); background: var(--secondary-background-color);
    padding: 0 14px; }
  .row { display: flex; justify-content: space-between; align-items: center; gap: 12px; min-height: 48px; }
  .row + .row { border-top: 1px solid var(--divider-color); }
  .stacked { flex-direction: column; align-items: stretch; justify-content: center; gap: 8px; padding: 10px 0; }
  .line { display: flex; justify-content: space-between; gap: 12px; }
  .group .segmented { background: var(--divider-color); }
  .switch { appearance: none; position: relative; flex: none; width: 44px; height: 26px; margin: 0; cursor: pointer;
    border-radius: 999px; background: var(--disabled-color, var(--divider-color)); transition: background 0.2s; }
  .switch::after { content: ""; position: absolute; top: 2px; left: 2px; width: 22px; height: 22px; border-radius: 50%;
    background: var(--card-background-color); box-shadow: 0 1px 3px rgba(0, 0, 0, 0.3); transition: transform 0.2s; }
  .switch:checked { background: var(--primary-color); }
  .switch:checked::after { transform: translateX(18px); }
  input[type="range"] { width: 100%; margin: 0; accent-color: var(--primary-color); }
  .track { height: 6px; border-radius: 999px; background: var(--divider-color); overflow: hidden; }
  .fill { height: 100%; border-radius: inherit; background: var(--primary-color); }
  .fill.low { background: var(--error-color); }
  .station { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; }
  @media (prefers-reduced-motion: reduce) { .switch, .switch::after { transition: none; } }
`;

// 2026-12-06: bits of the "supported_features" of a vacuum.
const FEATURES = { pause: 4, stop: 8, return_to_base: 16, locate: 512 };

const ICONS = {
  start: "mdi:play", pause: "mdi:pause", stop: "mdi:stop", return_to_base: "mdi:home-import-outline",
  locate: "mdi:map-marker", empty_dust_bin: "mdi:delete-empty", wash_mop: "mdi:water",
  start_drying: "mdi:fan", stop_drying: "mdi:fan-off",
};
const LOW_LIFE = 15; // percent
// 2026-11-30: map zoom.
const MAX_ZOOM = 4;
const NAME_SIZE = 10; // 2026-12-01: room names, in units of the map before zoom (6 and 8 were too small to read)
const DRAG_THRESHOLD = 6; // screen pixels a finger may move and still count as a tap

function svg(tag, attributes) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

const Base = typeof HTMLElement === "undefined" ? class {} : HTMLElement;

class VacuumCard extends Base {
  static getConfigElement() {
    return document.createElement(EDITOR);
  }

  static getStubConfig(hass) {
    return stubConfig(hass);
  }

  setConfig(config) {
    if (!config?.entity?.startsWith("vacuum.")) throw new Error("Choose a vacuum entity");
    this._config = withDefaults(config);
    this._selected = new Set();
    // Room numbers chosen on the map. Kept apart from areas: they go to a different action.
    this._rooms = new Set();
    this._mapDate = null;
    // The zone drawn on the map [x0, y0, x1, y1], in the units of the picture.
    this._zone = null;
    this._zoneSmall = false;
    this._mode = "rooms";
    // What of the picture is shown: zoom factor and top left corner.
    this._view = { zoom: 1, x: 0, y: 0 };
    this._moved = false;
    this._dragging = false;
    this._seen = null;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  disconnectedCallback() {
    this._dragging = false;
  }

  getCardSize() {
    return this._config?.show_map ? 8 : 4;
  }

  /** True when something the card shows has changed, so it is not rebuilt on every update. */
  _changed(entities) {
    const seen = [this._config, this._hass.locale?.language, this._hass.areas,
      ...[this._config.entity, ...Object.values(entities)].map((id) => this._hass.states[id])];
    const same = this._seen && seen.length === this._seen.length && seen.every((item, i) => item === this._seen[i]);
    this._seen = seen;
    return !same;
  }

  _call(domain, service, data) {
    // Home Assistant shows its own message when a call fails.
    this._hass.callService(domain, service, data)?.catch?.(() => {});
  }

  _name(id) {
    const full = this._hass.states[id].attributes.friendly_name || id;
    const device = this._hass.devices?.[this._hass.entities?.[id]?.device_id];
    const prefix = device?.name_by_user || device?.name;
    return prefix && full.startsWith(`${prefix} `) ? full.slice(prefix.length + 1) : full;
  }

  _value(id) {
    const state = this._hass.states[id];
    if (this._hass.formatEntityState) return this._hass.formatEntityState(state);
    return `${state.state} ${state.attributes.unit_of_measurement || ""}`.trim();
  }

  _button(label, onClick, properties = {}, icon) {
    const children = icon
      ? [element("ha-icon", { icon }), element("span", { textContent: label })]
      : [element("span", { textContent: label })];
    const button = element("button", { type: "button", ...properties }, children);
    button.addEventListener("click", onClick);
    return button;
  }

  /** A row of choices where one is selected, as in a segmented control. */
  _segmented(label, options, current, onChange, disabled) {
    const group = element("div", { className: "segmented" }, options.map(([value, name]) => {
      const button = this._button(name, () => onChange(value), { disabled });
      button.setAttribute("aria-pressed", String(value === current));
      return button;
    }));
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", label);
    return group;
  }

  _section(title, ...content) {
    return element("div", { className: "section" }, [
      title ? element("div", { className: "heading", textContent: title }) : null, ...content,
    ]);
  }

  _row(label, control) {
    return element("div", { className: "row" }, [element("span", { textContent: label }), control]);
  }

  _stackedRow(label, control, value) {
    return element("div", { className: "row stacked" }, [
      element("div", { className: "line" }, [
        element("span", { textContent: label }),
        value === undefined ? null : element("span", { className: "label", textContent: value }),
      ]),
      control,
    ]);
  }

  _render() {
    if (!this._config || !this._hass) return;
    // Rebuilding the card would cut a drawing in two. It is done when the finger is lifted.
    if (this._dragging) return;
    const hass = this._hass;
    const config = this._config;
    const entities = findEntities(hass, config.entity);
    if (!this._changed(entities)) return;

    const root = this.shadowRoot || this.attachShadow({ mode: "open" });
    const card = element("ha-card");
    root.replaceChildren(element("style", { textContent: STYLE }), card);
    const vacuum = hass.states[config.entity];
    if (!vacuum) {
      card.append(element("div", { textContent: text(hass, "missing") }));
      return;
    }
    const offline = vacuum.state === "unavailable";
    const target = { entity_id: config.entity };

    // Set again by the map, only while its choice is on screen.
    this._pending = null;
    this._header(card, vacuum, entities);
    if (config.show_map) this._map(card, entities.map, target, offline);
    if (config.show_controls) this._controls(card, vacuum, target, offline);
    if (config.show_fan_speed && vacuum.attributes.fan_speed_list) {
      const name = (speed) => hass.formatEntityAttributeValue?.(vacuum, "fan_speed", speed) || speed;
      card.append(this._section(text(hass, "fan"), this._segmented(
        text(hass, "fan"), vacuum.attributes.fan_speed_list.map((speed) => [speed, name(speed)]),
        vacuum.attributes.fan_speed,
        (speed) => this._call("vacuum", "set_fan_speed", { ...target, fan_speed: speed }), offline)));
    }
    if (config.show_cleaning_mode) this._cleaningMode(card, entities);
    if (config.areas.length) this._areas(card);
    if (config.show_cleaning_stats) this._stats(card, entities);
    if (config.show_settings) this._settings(card, entities);
    if (config.show_station) this._station(card, entities);
    if (config.show_consumables) this._consumables(card, entities);
  }

  _header(card, vacuum, entities) {
    const config = this._config;
    const title = element("div", {}, [
      element("div", {
        className: "title", textContent: config.title || vacuum.attributes.friendly_name || config.entity,
      }),
      config.show_status
        ? element("div", { className: "subtitle", textContent: this._value(config.entity) }) : null,
    ]);
    const battery = config.show_status && entities.battery
      ? element("div", { className: "badge" }, [
        element("ha-icon", { icon: "mdi:battery" }),
        element("span", { textContent: this._value(entities.battery) }),
      ]) : null;
    card.append(element("div", { className: "header" }, [title, battery]));
  }

  /** What was chosen on the map, as the action that cleans it, or null. */
  _chosen() {
    if (this._selected.size) {
      return { domain: "vacuum", service: "clean_area", data: { cleaning_area_id: [...this._selected] },
        count: this._selected.size };
    }
    if (this._pending === "rooms" && this._rooms.size) {
      return { domain: PLATFORM, service: "clean_rooms", data: { rooms: [...this._rooms] }, count: this._rooms.size };
    }
    if (this._pending === "zone" && this._zone) {
      return { domain: PLATFORM, service: "clean_zone", data: { zone: this._zone, map_date: this._mapDate } };
    }
    return null;
  }

  _cleanChosen(chosen, target) {
    this._call(chosen.domain, chosen.service, { ...target, ...chosen.data });
    this._forget();
    this._selected.clear();
    this._redraw();
  }

  /** Drops what was chosen on the map. */
  _forget() {
    this._rooms.clear();
    this._zone = null;
    this._zoneSmall = false;
  }

  _controls(card, vacuum, target, offline) {
    // One main button that follows what the robot is doing.
    // 2026-12-06: only the buttons this robot model supports. Without the information, all are shown.
    const features = vacuum.attributes.supported_features;
    const supported = (service) => features === undefined || (features & FEATURES[service]) !== 0;
    const main = ["cleaning", "returning"].includes(vacuum.state) && supported("pause") ? "pause" : "start";
    const services = [main, "stop", "return_to_base", "locate"].filter((service) => service === main || supported(service));
    card.append(element("div", { className: "controls" }, services.map((service) => {
      // 2026-11-30: with something chosen on the map, Start cleans only that.
      const chosen = service === "start" ? this._chosen() : null;
      const label = text(this._hass, service) + (chosen?.count ? ` (${chosen.count})` : "");
      return this._button(
        label,
        () => (chosen ? this._cleanChosen(chosen, target) : this._call("vacuum", service, target)),
        { disabled: offline, className: service === main ? "action primary" : "action" }, ICONS[service]);
    })));
  }

  _map(card, id, target, offline) {
    const state = id && this._hass.states[id];
    // 2026-12-06: a robot model without a readable map has no map entity, so nothing is said about it.
    if (!id) return;
    const picture = state?.attributes.entity_picture;
    if (!picture || state.state === "unavailable" || state.state === "unknown") {
      this._forget();
      card.append(element("div", { className: "hint", textContent: text(this._hass, "no_map") }));
      return;
    }
    // A new map may give the same number to another place, so the choice is dropped.
    if (this._mapDate !== state.state) {
      this._forget();
      this._view = { zoom: 1, x: 0, y: 0 };
      this._mapDate = state.state;
    }
    // The state is the date of the map, so a new map is loaded even though the address is alike.
    const separator = picture.includes("?") ? "&" : "?";
    const source = `${picture}${separator}state=${encodeURIComponent(state.state)}`;
    const { rooms = {}, room_shapes: shapes = {}, shape_size: size, zone_min_size: zoneMin } = state.attributes;
    if (!(size?.[0] > 0 && size[1] > 0)) {
      card.append(element("img", { className: "map", alt: text(this._hass, "show_map"), src: source }));
      return;
    }

    // Picture, room shapes and zone share one coordinate space, so they stay aligned at any size and zoom.
    const [width, height] = size;
    const drawing = svg("svg", { preserveAspectRatio: "xMidYMid meet" });
    drawing.append(svg("image", { href: source, width, height, preserveAspectRatio: "none" }));
    const canPick = this._config.select_on_map && Object.keys(shapes).length > 0;
    const canDraw = this._config.draw_zone && zoneMin > 0;
    const mode = canPick && (this._mode === "rooms" || !canDraw) ? "rooms" : canDraw ? "zone" : null;
    this._pending = mode;

    const modes = canPick && canDraw ? this._segmented(
      text(this._hass, "map_mode"),
      ["rooms", "zone"].map((value) => [value, text(this._hass, `${value}_mode`)]), mode,
      (value) => {
        // A choice that is no longer on screen must not be what Start cleans later.
        if (value !== this._mode) this._forget();
        this._mode = value;
        this._redraw();
      }) : null;
    // 2026-12-01: the names of the rooms. They are not part of the picture, whose font has no accents.
    const names = Object.entries(state.attributes.room_labels || {}).filter(([room]) => rooms[room])
      .map(([room, [x, y]]) => {
        const name = svg("text", { x, y, class: "name" });
        name.textContent = rooms[room];
        return name;
      });
    const box = svg("rect", { class: "zone" });
    this._gestures(drawing, size, mode === "zone" ? { box, minimum: zoneMin } : null, names);
    const frame = element("div", { className: "map" }, [drawing]);

    let chips = [];
    if (mode === "rooms") {
      for (const [room, path] of Object.entries(shapes)) {
        const shape = svg("path", {
          d: path, class: "shape", role: "button", tabindex: "0",
          "aria-label": this._roomName(rooms, room), "aria-pressed": String(this._rooms.has(room)),
        });
        shape.addEventListener("click", () => {
          // The end of a move or of a pinch is not a tap.
          if (!this._moved) this._toggleRoom(room);
        });
        shape.addEventListener("keydown", (event) => {
          if (event.key !== "Enter" && event.key !== " ") return;
          event.preventDefault();
          this._toggleRoom(room);
        });
        drawing.append(shape);
      }
      // The numbered buttons are the same choice, easier to hit than a small room. They can be hidden:
      // tapping the map works without them.
      chips = (this._config.show_room_buttons ? Object.keys(rooms) : []).map((room) => {
        const chip = this._button(this._roomName(rooms, room), () => this._toggleRoom(room), { disabled: offline });
        chip.setAttribute("aria-pressed", String(this._rooms.has(room)));
        return chip;
      });
    }

    // After the shapes, so a chosen room does not cover its name.
    drawing.append(...names);

    card.append(this._section(null, modes, frame,
      chips.length ? element("div", { className: "chips" }, chips) : null,
      mode ? this._mapHint(mode) : null));
  }

  /** Says what Start will do. */
  _mapHint(mode) {
    const chosen = mode === "rooms" ? this._rooms.size : this._zone;
    let hint = text(this._hass, mode === "rooms" ? "tap_hint" : this._zoneSmall ? "zone_small" : "zone_hint");
    if (chosen) {
      hint = this._config.show_controls
        ? text(this._hass, mode === "rooms" ? "rooms_ready" : "zone_ready").replace("{count}", this._rooms.size)
        : text(this._hass, "controls_needed");
    }
    return element("div", { className: "hint", textContent: hint });
  }

  /** Changes the part of the picture that is shown, never leaving the picture. */
  _setView([width, height], zoom, x, y) {
    const limited = Math.min(MAX_ZOOM, Math.max(1, zoom));
    const inside = (value, most) => Math.min(most, Math.max(0, value));
    this._view = { zoom: limited, x: inside(x, width - width / limited), y: inside(y, height - height / limited) };
  }

  /** Zooms while the point (u, v) of the picture stays where it is on the screen. */
  _zoomAt(size, factor, u, v) {
    const { zoom, x, y } = this._view;
    const next = Math.min(MAX_ZOOM, Math.max(1, zoom * factor));
    this._setView(size, next, u - ((u - x) * zoom) / next, v - ((v - y) * zoom) / next);
  }

  _viewBox([width, height]) {
    const { zoom, x, y } = this._view;
    return [x, y, width / zoom, height / zoom].map((value) => Math.round(value * 100) / 100).join(" ");
  }

  /**
   * Mouse, finger and pen on the map: two fingers zoom and move, one finger moves a zoomed map,
   * or draws the zone when "zone" is given. Nothing here sends anything to the robot.
   */
  _gestures(drawing, size, zone, names) {
    const [width, height] = size;
    const show = ([x0, y0, x1, y1]) => {
      zone.box.setAttribute("x", Math.min(x0, x1));
      zone.box.setAttribute("y", Math.min(y0, y1));
      zone.box.setAttribute("width", Math.abs(x1 - x0));
      zone.box.setAttribute("height", Math.abs(y1 - y0));
    };
    const update = () => {
      drawing.setAttribute("viewBox", this._viewBox(size));
      drawing.setAttribute("class", zone ? "drawing" : this._view.zoom > 1 ? "zoomed" : "");
      // Names grow less than the map, so zooming in makes room for them.
      for (const name of names) name.setAttribute("font-size", NAME_SIZE / Math.sqrt(this._view.zoom));
    };
    update();
    if (zone && this._zone) {
      show(this._zone);
      drawing.append(zone.box);
    }

    // From the screen to the picture, also when the picture does not fill the whole element.
    const point = ({ x, y }) => {
      const matrix = drawing.getScreenCTM().inverse();
      return [matrix.a * x + matrix.c * y + matrix.e, matrix.b * x + matrix.d * y + matrix.f];
    };
    const onPicture = (place) => point(place).map(
      (value, axis) => Math.round(Math.min(size[axis], Math.max(0, value)) * 10) / 10);
    const move = (from, to) => {
      const [u0, v0] = point(from);
      const [u1, v1] = point(to);
      this._setView(size, this._view.zoom, this._view.x + u0 - u1, this._view.y + v0 - v1);
      update();
    };
    const pointers = new Map();
    const spread = () => {
      const [a, b] = [...pointers.values()];
      return { distance: Math.hypot(a.x - b.x, a.y - b.y), middle: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 } };
    };
    let gesture = null; // "tap", "pan", "draw", "pinch" or "over"
    let down = null;
    let start = null;
    let end = null;
    const hold = (id) => drawing.setPointerCapture?.(id);

    drawing.addEventListener("pointerdown", (event) => {
      if (event.button > 0 || pointers.size >= 2) return;
      const place = { x: event.clientX, y: event.clientY };
      pointers.set(event.pointerId, place);
      if (pointers.size === 2) {
        // A second finger: what looked like a drawing was the start of a pinch.
        if (gesture === "draw") {
          if (this._zone) show(this._zone);
          else show([0, 0, 0, 0]);
        }
        gesture = "pinch";
        this._moved = this._dragging = true;
        for (const id of pointers.keys()) hold(id);
        return;
      }
      this._moved = false;
      down = place;
      if (!zone) {
        gesture = "tap";
        return;
      }
      event.preventDefault();
      hold(event.pointerId);
      gesture = "draw";
      this._dragging = true;
      start = end = onPicture(place);
      show([...start, ...end]);
      drawing.append(zone.box);
    });

    drawing.addEventListener("pointermove", (event) => {
      const before = pointers.get(event.pointerId);
      if (!before) return;
      const place = { x: event.clientX, y: event.clientY };
      if (gesture === "pinch") {
        const old = spread();
        pointers.set(event.pointerId, place);
        const now = spread();
        if (old.distance > 0 && now.distance > 0) {
          this._zoomAt(size, now.distance / old.distance, ...point(old.middle));
          update();
          move(old.middle, now.middle);
        }
        return;
      }
      if (gesture === "tap") {
        if (this._view.zoom <= 1 || Math.hypot(place.x - down.x, place.y - down.y) < DRAG_THRESHOLD) return;
        // Only now: capturing on the first touch would take the tap away from the room.
        hold(event.pointerId);
        gesture = "pan";
        this._moved = this._dragging = true;
      }
      pointers.set(event.pointerId, place);
      if (gesture === "pan") move(before, place);
      if (gesture === "draw") {
        end = onPicture(place);
        show([...start, ...end]);
      }
    });

    const release = (event, cancelled) => {
      if (!pointers.delete(event.pointerId)) return;
      if (gesture === "draw") {
        if (!cancelled) end = onPicture({ x: event.clientX, y: event.clientY });
        const area = [Math.min(start[0], end[0]), Math.min(start[1], end[1]),
          Math.max(start[0], end[0]), Math.max(start[1], end[1])];
        const big = area[2] - area[0] >= zone.minimum && area[3] - area[1] >= zone.minimum;
        // A drawing the browser took away may not be what was meant.
        this._zone = !cancelled && big ? area : null;
        if (this._zone) this._selected.clear();
        // A tap only erases the zone: it is not a drawing that came out too small.
        const tapped = !cancelled && Math.hypot(event.clientX - down.x, event.clientY - down.y) < DRAG_THRESHOLD;
        this._zoneSmall = !cancelled && !big && !tapped;
      }
      // After a pinch, the finger that stays down does nothing.
      gesture = pointers.size ? "over" : null;
      if (!gesture && this._dragging) {
        this._dragging = false;
        this._redraw();
      }
    };
    drawing.addEventListener("pointerup", (event) => release(event, false));
    drawing.addEventListener("pointercancel", (event) => release(event, true));
    drawing.addEventListener("lostpointercapture", (event) => {
      // A room losing the touch to the map also arrives here, and is not the end of anything.
      if (!event.target || event.target === drawing) release(event, true);
    });
    drawing.addEventListener("pointerleave", (event) => {
      if (gesture === "tap") release(event, true);
    });
    // The wheel zooms, as does a trackpad pinch (it arrives as the wheel with Ctrl).
    drawing.addEventListener("wheel", (event) => {
      if (!event.deltaY) return;
      const { zoom } = this._view;
      // With nothing left to zoom, the page scrolls on. A pinch must never zoom the whole page.
      if (!event.ctrlKey && (event.deltaY > 0 ? zoom <= 1 : zoom >= MAX_ZOOM)) return;
      event.preventDefault();
      // Some mice count in lines instead of pixels. A pinch sends much smaller steps than a wheel.
      const pixels = event.deltaY * (event.deltaMode === 1 ? 33 : 1);
      const factor = Math.exp(-pixels / (event.ctrlKey ? 100 : 300));
      this._zoomAt(size, factor, ...point({ x: event.clientX, y: event.clientY }));
      // No rebuild here: replacing the map would cut the gesture in two.
      update();
    }, { passive: false });
  }

  /** The name from the map, or a numbered one in the user's language. */
  _roomName(rooms, room) {
    return !rooms[room] || rooms[room] === `Room ${room}` ? `${text(this._hass, "room")} ${room}` : rooms[room];
  }

  _toggleRoom(room) {
    this._selected.clear();
    if (!this._rooms.delete(room)) this._rooms.add(room);
    this._redraw();
  }

  _areas(card) {
    const hass = this._hass;
    const choices = this._config.areas.filter((area) => hass.areas?.[area]).map((area) => {
      const button = this._button(hass.areas[area].name, () => {
        this._forget();
        if (!this._selected.delete(area)) this._selected.add(area);
        this._redraw();
      });
      button.setAttribute("aria-pressed", String(this._selected.has(area)));
      return button;
    });
    card.append(this._section(text(hass, "rooms"), element("div", { className: "chips" }, choices)));
  }

  _redraw() {
    this._seen = null;
    this._render();
  }

  _stats(card, entities) {
    const ids = STATS.map((role) => entities[role]).filter(Boolean);
    if (!ids.length) return;
    card.append(this._section(null, element("div", { className: "tiles" }, ids.map((id) =>
      element("div", { className: "tile" }, [
        element("span", { className: "value", textContent: this._value(id) }),
        element("span", { className: "label", textContent: this._name(id) }),
      ])))));
  }

  /** The options of a select entity as a segmented control. */
  _selectControl(id, label) {
    const hass = this._hass;
    const state = hass.states[id];
    const name = (option) => hass.formatEntityState?.({ ...state, state: option }) || option;
    return this._segmented(
      label, (state.attributes.options || []).map((option) => [option, name(option)]), state.state,
      (option) => this._call("select", "select_option", { entity_id: id, option }),
      state.state === "unavailable");
  }

  /** The water level goes with the cleaning mode, when the card shows that. */
  _waterWithMode(entities) {
    return Boolean(this._config.show_cleaning_mode && entities.cleaning_mode && entities.mop_water_level);
  }

  _cleaningMode(card, entities) {
    const id = entities.cleaning_mode;
    if (!id) return;
    const title = text(this._hass, "show_cleaning_mode");
    const content = [this._selectControl(id, title)];
    // 2026-12-21: the water level sits under the mode and is hidden when the robot only vacuums.
    // An unknown mode still shows it, so it is never out of reach.
    const level = entities.mop_water_level;
    if (this._waterWithMode(entities) && this._hass.states[id].state !== "sweeping") {
      content.push(element("div", { className: "label", textContent: this._name(level) }),
        this._selectControl(level, this._name(level)));
    }
    card.append(this._section(title, ...content));
  }

  _settings(card, entities) {
    const hass = this._hass;
    const rows = [];
    const level = entities.mop_water_level;
    if (level && !this._waterWithMode(entities)) rows.push(this._stackedRow(this._name(level), this._selectControl(level, this._name(level))));
    const volume = entities.volume;
    if (volume) {
      const slider = element("input", {
        type: "range", min: 0, max: 100, step: 1, disabled: hass.states[volume].state === "unavailable",
      });
      slider.value = hass.states[volume].state;
      slider.setAttribute("aria-label", this._name(volume));
      slider.addEventListener("change", () =>
        this._call("number", "set_value", { entity_id: volume, value: Number(slider.value) }));
      rows.push(this._stackedRow(this._name(volume), slider, this._value(volume)));
    }
    for (const id of SWITCHES.map((role) => entities[role]).filter(Boolean)) {
      const box = element("input", {
        type: "checkbox", className: "switch", checked: hass.states[id].state === "on",
        disabled: hass.states[id].state === "unavailable",
      });
      box.setAttribute("role", "switch");
      box.setAttribute("aria-label", this._name(id));
      box.addEventListener("change", () =>
        this._call("switch", box.checked ? "turn_on" : "turn_off", { entity_id: id }));
      rows.push(this._row(this._name(id), box));
    }
    if (rows.length) {
      card.append(this._section(text(hass, "show_settings"), element("div", { className: "group" }, rows)));
    }
  }

  _station(card, entities) {
    const roles = STATION.filter((role) => entities[role]);
    if (!roles.length) return;
    card.append(this._section(text(this._hass, "show_station"), element("div", { className: "station" },
      roles.map((role) => {
        const id = entities[role];
        return this._button(
          this._name(id), () => this._call("button", "press", { entity_id: id }),
          { className: "action", disabled: this._hass.states[id].state === "unavailable" }, ICONS[role]);
      }))));
  }

  _consumables(card, entities) {
    const ids = CONSUMABLES.map((role) => entities[role]).filter(Boolean);
    if (!ids.length) return;
    card.append(this._section(text(this._hass, "show_consumables"), element("div", { className: "group" },
      ids.map((id) => {
        const left = Number(this._hass.states[id].state);
        const percent = Number.isFinite(left) ? Math.min(100, Math.max(0, left)) : 0;
        const fill = element("div", { className: percent <= LOW_LIFE ? "fill low" : "fill" });
        fill.style.width = `${percent}%`;
        return this._stackedRow(this._name(id), element("div", { className: "track" }, [fill]), this._value(id));
      }))));
  }
}

export function editorSchema() {
  return [
    { name: "entity", required: true, selector: { entity: { filter: { integration: PLATFORM, domain: "vacuum" } } } },
    { name: "title", selector: { text: {} } },
    ...Object.keys(OPTIONS).map((name) => ({ name, selector: { boolean: {} } })),
    { name: "areas", selector: { area: { multiple: true } } },
  ];
}

class VacuumCardEditor extends Base {
  setConfig(config) {
    this._config = config;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  _render() {
    if (!this._config || !this._hass) return;
    if (!this._form) {
      // ha-form is Home Assistant's own form element.
      this._form = element("ha-form");
      this._form.computeLabel = (field) => text(this._hass, field.name);
      this._form.computeHelper = (field) => (field.name === "areas" ? text(this._hass, "area_hint") : "");
      this._form.addEventListener("value-changed", (event) => {
        event.stopPropagation();
        this.dispatchEvent(new CustomEvent("config-changed", {
          detail: { config: event.detail.value }, bubbles: true, composed: true,
        }));
      });
      this.append(this._form);
    }
    this._form.hass = this._hass;
    this._form.schema = editorSchema();
    this._form.data = withDefaults(this._config);
  }
}

if (typeof customElements !== "undefined" && !customElements.get(CARD)) {
  customElements.define(CARD, VacuumCard);
  customElements.define(EDITOR, VacuumCardEditor);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: CARD,
    name: "Xiaomi Local Vacuum",
    description: "Map, controls and information of the vacuum, with sections that can be hidden.",
    preview: true,
  });
}
