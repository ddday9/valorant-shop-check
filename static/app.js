"use strict";
const $ = (s) => document.querySelector(s);
const tg = window.Telegram?.WebApp;
const init = tg?.initData;
const dialog = $("dialog");
const grid = $("#grid");
const sheet = $("#sheet");
const sections = ["Магазин", "Каталог", "Избранное"];
const icons = [
  "M4 8h16l1 13H3L4 8zm4 1V6a4 4 0 0 1 8 0v3",
  "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  "M20.5 5.5a5.4 5.4 0 0 0-7.7 0l-.8.8-.8-.8a5.45 5.45 0 1 0-7.7 7.7l8.5 8 8.5-8a5.4 5.4 0 0 0 0-7.7Z",
  "M3 7h3m4 0h11M3 17h11m4 0h3M6 4v6h4V4zM14 14v6h4v-6z",
  "M21 13a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 9v4l3 2M10 1h4",
  "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M7 9l5 7 5-7",
];
const icon = (i) =>
  '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linejoin="round" stroke-linecap="round"><path d="' +
  icons[i] +
  '"/></svg>';
const example = [
  { id: "636c1f83-44f7-6bc4-0b24-88a1beb66c2d", vp: 2375 },
  { id: "5ac106cd-45ef-a26f-2058-f382f20c64db", vp: 4350 },
  { id: "9f6e4612-433b-aea9-1683-3db7aee90848", vp: 2175 },
  { id: "2b555f97-46bb-5949-3531-979f5bc817f0", vp: 1775 },
];
const colors = [
  "#358cc0",
  "#9652db",
  "#e04276",
  "#369b91",
  "#a77748",
  "#5f71be",
];
let skins,
  state = { favorites: [], shop: null },
  tab = 0,
  limit = 30,
  offset = 0;
let demo = !init,
  active = null,
  toastTimer,
  busy = false;
const now = () => Math.floor(Date.now() / 1000) + offset;
const text = (s) =>
  String(s)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
const button = (action, label, primary = false) =>
  '<button class="' +
  (primary ? "primary" : "secondary") +
  '" data-action="' +
  action +
  '">' +
  label +
  "</button>";

function message(msg) {
  if (dialog.open) dialog.close();
  $("#toast").textContent = msg;
  $("#toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("#toast").hidden = true), 3500);
}
async function api(path, method = "GET") {
  const response = await fetch("/api/" + path, {
    method,
    headers: { Authorization: "tma " + init },
  });
  if (response.status === 401)
    throw Error("Сессия истекла. Открой приложение заново в Telegram.");
  if (!response.ok)
    throw Error("Не удалось сохранить данные. Попробуй ещё раз.");
  return response.json();
}
async function refresh() {
  if (init) {
    state = await api("me");
    offset = state.now - Math.floor(Date.now() / 1000);
  } else {
    try {
      state.favorites = JSON.parse(localStorage.getItem("saved") || "[]");
    } catch {}
  }
  demo = !init;
}
function picture(id) {
  const item = skins[id];
  const src = item.icon ? "weaponskins/" + item.icon : "weaponskinlevels/" + id;
  return (
    '<img loading="lazy" alt="" src="https://media.valorant-api.com/' +
    src +
    '/displayicon.png">'
  );
}
function price(vp) {
  return vp
    ? '<span class="price">' +
        icon(5) +
        vp.toLocaleString("ru-RU") +
        " VP</span>"
    : "";
}
function card({ id, vp }, i) {
  const [weapon, collection] = skins[id].name.split('"');
  const saved = state.favorites.includes(id);
  return (
    '<article style="--c:' +
    colors[i % colors.length] +
    '" data-id="' +
    id +
    '">' +
    '<button class="open" data-action="show"><span class="picture">' +
    picture(id) +
    "</span>" +
    (tab === 0 ? '<span class="n">// 0' + (i + 1) + "</span>" : "") +
    '<span class="weapon">' +
    text(collection ? weapon : "Холодное оружие") +
    "</span>" +
    '<span class="skin">' +
    text(collection || weapon) +
    "</span>" +
    price(vp) +
    "</button>" +
    '<button class="heart" data-action="save" aria-label="В избранное" aria-pressed="' +
    saved +
    '">' +
    icon(2) +
    "</button></article>"
  );
}
function clock() {
  const target = $("#clock");
  if (!target) return;
  const seconds = demo
    ? 86400 - (now() % 86400)
    : state.shop.expires_at - now();
  if (seconds <= 0) {
    state.shop = null;
    dialog.close();
    render();
    synchronize();
    return;
  }
  target.textContent = [
    Math.floor(seconds / 3600),
    Math.floor(seconds / 60) % 60,
    seconds % 60,
  ]
    .map((x) => String(x).padStart(2, "0"))
    .join(":");
}
function render() {
  if (!skins) return;
  $("h1").textContent = sections[tab];
  $("nav").innerHTML = sections
    .map(
      (s, i) =>
        '<button data-tab="' +
        i +
        '" ' +
        (tab === i ? 'aria-current="page"' : "") +
        ">" +
        icon(i) +
        s +
        "</button>",
    )
    .join("");
  $("#searchBox").hidden = tab !== 1;
  grid.className = tab === 1 ? "catalog" : "";
  $("#action").innerHTML = "";
  $("#notice").innerHTML = "";
  $("#more").hidden = true;
  let items;
  if (tab === 0) {
    if (!demo && !state.shop) {
      grid.innerHTML =
        '<section class="panel"><h2>Пока нет предложений</h2><p>' +
        (state.connected
          ? "Ключ создан. Свежие предложения ещё не поступили."
          : "Для личного магазина нужен внешний источник. Riot не публикует эти данные в открытом API.") +
        "</p>" +
        button("reload", "Проверить обновления", true) +
        button("example", "Посмотреть пример") +
        button("settings", "Настроить источник") +
        "</section>";
      return;
    }
    $("#action").innerHTML =
      '<small>До обновления</small><span class="time">' +
      icon(4) +
      '<span id="clock"></span></span>';
    if (demo)
      $("#notice").innerHTML =
        '<div class="hint"><span class="tag">ДЕМО</span>Пример, не твой личный магазин</div>';
    items = demo ? example : state.shop.offers;
  } else {
    const query = $("input").value.trim().toLowerCase();
    const ids =
      tab === 1
        ? Object.keys(skins).filter((id) =>
            skins[id].name.toLowerCase().includes(query),
          )
        : state.favorites.filter((id) => skins[id]);
    items = ids.slice(0, limit).map((id) => ({ id }));
    $("#action").textContent = ids.length.toLocaleString("ru-RU");
    $("#more").hidden = limit >= ids.length;
    if (!items.length) {
      grid.innerHTML =
        tab === 1
          ? "<p>Ничего не найдено</p>"
          : '<section class="panel"><h2>Здесь пока пусто</h2><p>Нажми на сердечко на карточке скина, чтобы сохранить его.</p>' +
            button("catalog", "Открыть каталог", true) +
            "</section>";
      return;
    }
  }
  grid.innerHTML = items.map(card).join("");
  if (tab === 0 && init)
    grid.insertAdjacentHTML(
      "beforeend",
      button(demo ? "back" : "reload", demo ? "К моему магазину" : "Обновить"),
    );
  clock();
}
function details(id) {
  const offer =
    tab === 0 && (demo ? example : state.shop.offers).find((o) => o.id === id);
  active = id;
  sheet.innerHTML =
    '<div class="art" style="--c:' +
    document
      .querySelector('[data-id="' + id + '"]')
      .style.getPropertyValue("--c") +
    '">' +
    picture(id) +
    "</div>" +
    '<h2 id="modalTitle">' +
    text(skins[id].name) +
    "</h2>" +
    price(offer?.vp) +
    (offer && demo ? "<p>Пример предложения</p>" : "") +
    button(
      "save",
      state.favorites.includes(id) ? "Убрать из избранного" : "В избранное",
      true,
    );
  dialog.showModal();
}
function settings() {
  sheet.innerHTML =
    '<h2 id="modalTitle">Источник данных</h2>' +
    "<p>Dropcheck не связан с Riot Games. Автоматического доступа к магазину Riot нет.</p>" +
    (init
      ? "<p>Ключ нужен только для внешней интеграции. С ним можно записать предложения в твой магазин. Создание ключа само по себе не подключает Riot.</p>" +
        (state.connected
          ? button("disconnect", "Отключить и очистить магазин")
          : button("key", "Создать ключ для API")) +
        button("forget", "Удалить мои данные")
      : "<p>В браузере открыт пример. Избранное хранится на этом устройстве. Для личного профиля открой приложение в Telegram.</p>") +
    "<p>Каталог и изображения · Valorant-API.com</p>";
  dialog.showModal();
}
async function save(id) {
  const saved = state.favorites.includes(id);
  if (init) await api("favorites/" + id, saved ? "DELETE" : "PUT");
  state.favorites = saved
    ? state.favorites.filter((x) => x !== id)
    : [id, ...state.favorites];
  if (!init) localStorage.setItem("saved", JSON.stringify(state.favorites));
  tg?.HapticFeedback?.selectionChanged();
  if (dialog.open) dialog.close();
  render();
}
async function synchronize() {
  try {
    await refresh();
    render();
  } catch (e) {
    message(e.message);
  }
}
function navigate(index) {
  tab = index;
  limit = 30;
  $("input").value = "";
  window.scrollTo(0, 0);
  if (tab === 0 && init) demo = false;
  render();
}
document.addEventListener("click", async (event) => {
  const el = event.target.closest("button");
  if (!el || busy || !skins) return;
  const id = el.closest("article")?.dataset.id || active;
  busy = true;
  try {
    if (el.dataset.tab !== undefined) {
      navigate(Number(el.dataset.tab));
      if (tab === 0 && init) await synchronize();
    }
    switch (el.dataset.action) {
      case "show":
        details(id);
        break;
      case "save":
        await save(id);
        break;
      case "catalog":
        navigate(1);
        break;
      case "example":
        demo = true;
        render();
        break;
      case "reload":
      case "back":
        await synchronize();
        break;
      case "settings":
        settings();
        break;
      case "key": {
        const { key } = await api("feed", "POST");
        state.connected = true;
        sheet.innerHTML =
          '<h2 id="modalTitle">Ключ для записи</h2><p>Сохрани ключ сейчас. Он показывается один раз. Передавай его только доверенному источнику.</p><code>' +
          text(key) +
          "</code>" +
          button("copy", "Скопировать", true);
        render();
        break;
      }
      case "copy":
        await navigator.clipboard.writeText($("code").textContent);
        el.textContent = "Скопировано";
        break;
      case "disconnect":
      case "forget": {
        const all = el.dataset.action === "forget";
        if (
          !confirm(
            all
              ? "Удалить избранное, ключ и магазин?"
              : "Удалить ключ и все предложения?",
          )
        )
          break;
        await api(all ? "me" : "feed", "DELETE");
        dialog.close();
        await synchronize();
        break;
      }
    }
  } catch (e) {
    message(e.message);
  } finally {
    busy = false;
  }
});
$("#profile").innerHTML = icon(3);
$("#profile").dataset.action = "settings";
$("#close").onclick = () => dialog.close();
dialog.onclose = () => {
  sheet.replaceChildren();
  active = null;
};
$("#more").onclick = () => {
  limit += 30;
  render();
};
$("input").oninput = () => {
  limit = 30;
  render();
};
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && init && !busy && !dialog.open && !demo) synchronize();
});
async function start() {
  tg?.ready();
  tg?.expand();
  try {
    const response = await fetch("/static/skins.json");
    skins = await response.json();
    await refresh();
    render();
    setInterval(clock, 1000);
  } catch (e) {
    grid.innerHTML =
      '<section class="panel"><p>' +
      text(e.message) +
      '</p><button class="primary">Повторить</button></section>';
    grid.querySelector("button").onclick = () => location.reload();
  }
}
start();
