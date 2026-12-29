const tg = window.Telegram?.WebApp;
const view = document.getElementById("view");
const REGIONS = {
  eu: "Европа", na: "Северная Америка", ap: "Азия и Океания",
  kr: "Корея", latam: "Латинская Америка", br: "Бразилия",
};
const DAY = 86400;
const PAGE = 24;
const sheet = document.getElementById("sheet");
const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "Europe/Moscow";
let me = null;
let timer = 0;
let tab = "store";
let catalog = null;
let favorites = [];

// --- сервер ---

class ApiError extends Error {
  constructor(code, message) { super(message); this.code = code; }
}

async function api(method, path, body) {
  let res;
  try {
    res = await fetch("/api" + path, {
      method,
      headers: { Authorization: "tma " + (tg?.initData || ""), "Content-Type": "application/json" },
      body: body && JSON.stringify(body),
    });
  } catch {
    throw new ApiError("offline", "Нет связи с сервером. Проверьте интернет.");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(data.error, data.message || "Сервер ответил ошибкой. Попробуйте позже.");
  return data;
}

// --- разметка ---

function show(id) {
  clearInterval(timer);
  onReturn = null;
  view.replaceChildren(document.getElementById(id).content.cloneNode(true));
  return (name) => view.querySelector(`[data-slot="${name}"]`);
}

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter(Boolean));
  return node;
}

function on(act, handler) {
  const button = view.querySelector(`[data-act="${act}"]`);
  button.addEventListener("click", async () => {
    button.disabled = true;
    try { await handler(button); } finally { button.disabled = false; }
  });
}

function fail(slot, error) {
  const node = slot("error");
  node.textContent = error.message;
  node.hidden = false;
  tg?.HapticFeedback?.notificationOccurred("error");
}

const num = (n) => n.toLocaleString("ru-RU");
const vp = (n) => (n == null ? "Цена неизвестна" : `${num(n)} VP`);

function plural(n, one, few, many) {
  const d = n % 10, h = n % 100;
  return d === 1 && h !== 11 ? one : d >= 2 && d <= 4 && (h < 12 || h > 14) ? few : many;
}

function left(expireAt) {
  const s = Math.max(0, expireAt - Date.now() / 1000);
  const n = s >= DAY ? Math.round(s / DAY) : Math.max(1, Math.round(s / 3600));
  return s >= DAY
    ? `ещё ${n} ${plural(n, "день", "дня", "дней")}`
    : `ещё ${n} ${plural(n, "час", "часа", "часов")}`;
}

// Скин на подложке. Если изображения нет, честно пишем об этом: пустое место непонятно.
function stage(src, name, lazy = true) {
  const box = el("span", { className: "stage" });
  const img = el("img", { alt: name, decoding: "async", loading: lazy ? "lazy" : "eager" });
  img.addEventListener("error", () => { box.textContent = "Изображение не загрузилось"; });
  img.src = src;
  box.append(img);
  return box;
}

const skinImage = (id, variant = 0) => `/img/skin/${id}/${variant}.png`;

const HEART = "M12 20.5 3.9 12.6a5.2 5.2 0 0 1 7.4-7.4l.7.7.7-.7a5.2 5.2 0 0 1 7.4 7.4z";

function heart(id) {
  const button = el("button", { className: "fav", type: "button" });
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", HEART);
  svg.append(path);
  button.append(svg);
  button.dataset.fav = id;
  button.addEventListener("click", () => toggleFavorite(id));
  paintHeart(button);
  return button;
}

function paintHeart(button) {
  const on = favorites.includes(button.dataset.fav);
  button.setAttribute("aria-pressed", on);
  button.setAttribute("aria-label", on ? "Убрать из избранного" : "Добавить в избранное");
}

async function toggleFavorite(id) {
  const on = favorites.includes(id);
  try {
    favorites = await api(on ? "DELETE" : "PUT", "/favorites/" + id);
    tg?.HapticFeedback?.selectionChanged();
  } catch (e) {
    return notify(e.message);
  }
  document.querySelectorAll("[data-fav]").forEach(paintHeart);
  if (tab === "favorites" && !sheet.open) showList();
}

function notify(text) {
  if (tg?.showAlert && tg.initData) tg.showAlert(text); else window.alert(text);
}

function card(item, daily = false) {
  const info = el("span", { className: "info" }, el("span", { className: "name", textContent: item.name }));
  if ("price" in item) info.append(el("span", { className: "price", textContent: vp(item.price) }));
  const tier = item.tier?.name || "";
  // В строке дня места мало: «Премиальное» вместо «Премиальное издание»
  const sub = el("span", { className: "sub" }, el("b", { textContent: daily ? tier.replace(/[\s-]издание$/, "") : tier }));
  if (item.discount) {
    sub.replaceChildren(`Скидка ${item.discount}%, было `, el("s", { textContent: num(item.base_price) }));
  } else if (!daily && item.variants?.length > 1) {
    const n = item.variants.length;
    sub.append(`, ${n}\u00a0${plural(n, "расцветка", "расцветки", "расцветок")}`);
  }
  info.append(sub);
  const open = el("button", { className: "open", type: "button" }, stage(skinImage(item.id), "", !daily), info);
  open.addEventListener("click", () => showSkin(item));
  const li = el("li", { className: "card" }, open, heart(item.id));
  li.dataset.tier = item.tier?.key || "";
  return li;
}

function showSkin(item) {
  const names = item.variants?.length ? item.variants : ["Базовый"];
  const close = el("button", { className: "link", type: "button", textContent: "Закрыть" });
  close.addEventListener("click", () => sheet.close());
  const fav = el("button", { className: "btn", type: "button" });
  const paint = () => { fav.textContent = favorites.includes(item.id) ? "Убрать из избранного" : "Добавить в избранное"; };
  fav.addEventListener("click", async () => { await toggleFavorite(item.id); paint(); });
  paint();
  sheet.replaceChildren(
    el("div", { className: "sheet-head" }, el("div", {},
      el("h2", { id: "sheet-title", textContent: item.name }), el("p", { textContent: item.tier?.name || "" })), close),
    ...names.map((name, n) => el("figure", {},
      stage(skinImage(item.id, n), `${item.name}, ${name.toLowerCase()}`, n > 1),
      names.length > 1 && el("figcaption", { textContent: name }))),
    el("div", { className: "sheet-foot" }, fav),
  );
  sheet.showModal();
  sheet.scrollTop = 0;
}

// --- экраны ---

// Вход через Riot Mobile. Подтверждения ждёт сервер, здесь только узнаём результат:
// пока человек в другом приложении, эта страница может быть остановлена.
function showLogin(reason) {
  const slot = show("t-login");
  if (reason) { slot("reason").textContent = reason; slot("reason").hidden = false; }
  const screen = view.firstElementChild;
  const phone = tg?.initData ? /android|ios/.test(tg.platform) : matchMedia("(pointer: coarse)").matches;
  slot("phone").hidden = !phone;
  slot("desktop").hidden = phone;
  const button = view.querySelector("[data-act=open]");
  const renew = view.querySelector("[data-act=renew]"), qr = view.querySelector(".qr");
  let url = "", waiting = false, renewals = 0, checking = false;
  const stale = (on) => { renew.hidden = !on; qr.hidden = on; };  // просроченный код не показываем

  const prepare = async () => {
    button.disabled = true;
    try {
      const login = await api("POST", "/link/mobile", { tz: timezone });
      if (!screen.isConnected) return;
      url = login.url;
      button.disabled = false;
      drawQr(qr, login.qr);
      stale(false);
    } catch (e) {
      url = "";
      stale(true);
      fail(slot, e);
      button.disabled = false;  // повторное нажатие попробует ещё раз
    }
  };
  const check = async () => {
    if (!url || checking) return;
    checking = true;
    try {
      const { status, message } = await api("GET", "/link/mobile");
      if (!screen.isConnected) return;
      if (status === "done") {
        clearInterval(timer);
        tg?.HapticFeedback?.notificationOccurred("success");
        slot("status").textContent = "Вход подтверждён, открываем магазин…";
        me = await api("GET", "/me");
        return await openStore();
      }
      if (status === "waiting") return;
      url = "";
      slot("status").textContent = "";
      if (waiting || status === "failed") fail(slot, new Error(message));
      waiting = false;
      if (renewals++ < 5) await prepare(); else stale(true);
    } catch { /* нет связи — следующая проверка через пару секунд */ } finally { checking = false; }
  };

  button.addEventListener("click", async () => {
    slot("error").hidden = true;
    renewals = 0;
    if (!url) await prepare();
    if (!url) return;
    waiting = true;
    slot("status").textContent = "Ждём подтверждения в Riot Mobile…";
    openUrl(url);
  });
  renew.addEventListener("click", () => { slot("error").hidden = true; renewals = 0; prepare(); });
  on("browser", () => showBrowserLogin());
  timer = setInterval(check, 2000);
  onReturn = check;
  prepare();
}

let onReturn = null;
document.addEventListener("visibilitychange", () => { if (!document.hidden) onReturn?.(); });

function openUrl(url) {
  if (tg?.initData && tg.openLink) tg.openLink(url); else window.open(url, "_blank", "noopener");
}

function drawQr(canvas, rows) {
  const cell = 8, quiet = 4;
  canvas.width = canvas.height = (rows.length + quiet * 2) * cell;
  const paint = canvas.getContext("2d");
  paint.fillStyle = "#fff";
  paint.fillRect(0, 0, canvas.width, canvas.height);
  paint.fillStyle = "#000";
  rows.forEach((row, y) => [...row].forEach((dark, x) => {
    if (dark === "1") paint.fillRect((x + quiet) * cell, (y + quiet) * cell, cell, cell);
  }));
}

function showBrowserLogin() {
  const slot = show("t-browser");
  const form = view.querySelector("form");
  const input = form.querySelector("textarea");
  const submit = form.querySelector("[type=submit]");
  on("back", () => showLogin());

  on("open", async () => {
    try {
      const { url } = await api("POST", "/link/start");
      openUrl(url);
    } catch (e) { fail(slot, e); }
  });
  on("paste", async () => {
    try {
      input.value = await navigator.clipboard.readText();
      if (looksReady()) form.requestSubmit(); else input.focus();
    } catch { input.focus(); }  // доступ к буферу закрыт — вставка обычным способом
  });
  const looksReady = () => /localhost\/redirect[?#]/.test(input.value);
  input.addEventListener("paste", () => setTimeout(() => looksReady() && form.requestSubmit()));

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    slot("error").hidden = true;
    submit.disabled = true;
    submit.textContent = "Подключаем…";
    try {
      me = await api("POST", "/link/finish", { url: input.value, tz: timezone });
      tg?.HapticFeedback?.notificationOccurred("success");
      await openStore();
    } catch (e) {
      fail(slot, e);
      submit.disabled = false;
      submit.textContent = "Подключить";
    }
  });
}

function showRegion() {
  const slot = show("t-region");
  for (const [id, name] of Object.entries(REGIONS)) {
    const button = el("button", { className: "btn btn-quiet", textContent: name });
    button.addEventListener("click", async () => {
      try { me = await api("PUT", "/region", { region: id }); await openStore(); } catch (e) { fail(slot, e); }
    });
    slot("choices").append(button);
  }
}

function showMessage(title, text, retry) {
  const slot = show("t-message");
  slot("title").textContent = title;
  slot("text").textContent = text;
  on("retry", retry);
}

function showLoading() {
  clearInterval(timer);
  view.replaceChildren(
    el("p", { className: "visually-hidden", role: "status", textContent: "Загружаем" }),
    el("div", { className: "first" },
      el("ul", { className: "cards cards-day" }, ...Array.from({ length: 4 }, () => el("li", { className: "card" })))));
}

// Каталог и избранное: один экран, разный набор скинов
function showList() {
  const slot = show("t-list");
  const saved = tab === "favorites";
  slot("title").textContent = saved ? "Избранное" : "Каталог";
  slot("search").hidden = saved;
  const query = view.querySelector("#query");
  const byId = new Map(catalog.map((s) => [s.id, s]));
  let found = [], shown = 0;

  const more = () => {
    slot("items").append(...found.slice(shown, shown + PAGE).map((item) => card(item)));
    shown = Math.min(shown + PAGE, found.length);
  };
  const search = () => {
    const words = query.value.toLowerCase().replace(/[«»"']/g, "").split(/\s+/).filter(Boolean);
    found = saved
      ? favorites.map((id) => byId.get(id)).filter(Boolean)
      : catalog.filter((s) => words.every((w) => s.name.toLowerCase().includes(w)));
    shown = 0;
    slot("items").replaceChildren();
    slot("count").textContent = num(found.length);
    slot("empty").hidden = found.length > 0;
    slot("empty").textContent = saved
      ? "Нажмите на сердечко у скина. Когда он появится в магазине, бот отметит это в ежедневном сообщении."
      : "Ничего не нашлось. Попробуйте название оружия, например Vandal, или коллекции.";
    more();
  };
  query.addEventListener("input", search);
  search();
  new IntersectionObserver((e) => e[0].isIntersecting && shown < found.length && more(), { rootMargin: "600px" })
    .observe(slot("more"));
}

function showStore(store) {
  const slot = show("t-store");
  slot("wallet").textContent = store.wallet ? vp(store.wallet.vp) : "";
  slot("skins").append(...store.skins.map((item) => card(item, true)));
  slot("notice").hidden = me.active;
  if (store.night_market) {
    slot("night").hidden = false;
    slot("night-left").textContent = left(store.night_market.expire_at);
    slot("night-items").append(...store.night_market.items.map((item) => card(item)));
  }
  if (store.bundles.length) {
    slot("bundles-wrap").hidden = false;
    slot("bundles").append(...store.bundles.map((b) =>
      el("li", {}, stage(`/img/bundle/${b.id}/0.png`, ""), el("div", { className: "info" },
        el("h3", { className: "name", textContent: b.name }),
        el("span", { className: "price", textContent: vp(b.price) }),
        el("p", { className: "sub", textContent: left(b.expire_at) })))));
  }
  on("relogin", () => showLogin());
  on("refresh", () => loadStore(true));
  startTimer(slot, store.skins_expire_at);
  bindSettings(slot);
}

function startTimer(slot, expireAt) {
  const time = slot("timer"), drain = slot("drain");
  // Небольшой разброс, чтобы в момент смены все приложения не пришли к серверу разом
  const reloadAt = expireAt + 3 + Math.random() * 12;
  const tick = () => {
    const now = Date.now() / 1000;
    const s = Math.max(0, Math.floor(expireAt - now));
    time.textContent = [s / 3600, (s % 3600) / 60, s % 60].map((v) => String(Math.floor(v)).padStart(2, "0")).join(":");
    drain.style.transform = `scaleX(${Math.min(1, s / DAY)})`;
    if (now >= reloadAt) { clearInterval(timer); loadStore(); }
  };
  tick();
  timer = setInterval(tick, 1000);
}

function bindSettings(slot) {
  const notify = view.querySelector("#notify"), hour = view.querySelector("#hour"), region = view.querySelector("#region");
  hour.append(...Array.from({ length: 24 }, (_, h) => new Option(`${String(h).padStart(2, "0")}:00`, h)));
  region.append(...Object.entries(REGIONS).map(([id, name]) => new Option(name, id)));
  const sync = () => {
    notify.checked = me.notify.enabled;
    hour.value = me.notify.hour;
    region.value = me.region;
    slot("name").textContent = me.name;
  };
  sync();

  const saveNotify = async () => {
    slot("error").hidden = true;
    try {
      if (notify.checked && tg?.requestWriteAccess && !tg.initDataUnsafe?.user?.allows_write_to_pm) tg.requestWriteAccess();
      me = await api("PUT", "/notify", { enabled: notify.checked, hour: Number(hour.value), tz: timezone });
    } catch (e) { fail(slot, e); }
    sync();
  };
  notify.addEventListener("change", saveNotify);
  hour.addEventListener("change", saveNotify);
  region.addEventListener("change", async () => {
    try { me = await api("PUT", "/region", { region: region.value }); await loadStore(); }
    catch (e) { fail(slot, e); sync(); }
  });
  on("unlink", async () => {
    if (!(await confirmBox("Отключить аккаунт? Сессия, настройки и избранное будут удалены."))) return;
    try { me = await api("DELETE", "/account"); favorites = []; showLogin(); } catch (e) { fail(slot, e); }
  });
}

function confirmBox(text) {
  return tg?.showConfirm && tg.initData
    ? new Promise((resolve) => tg.showConfirm(text, resolve))
    : Promise.resolve(window.confirm(text));
}

// --- переходы ---

async function openStore() {
  if (!me.linked) return showLogin();
  if (!me.region) return showRegion();
  return loadStore();
}

async function loadStore(force = false) {
  if (!force) showLoading();
  try {
    const store = await api("GET", "/store" + (force ? "?force=true" : ""));
    if (tab === "store") showStore(store);
  } catch (e) {
    if (tab !== "store") return;
    if (e.code === "session_expired") return showLogin(e.message);
    if (e.code === "region_unknown" || e.code === "shop_not_found") return showRegion();
    showMessage("Магазин не загрузился", e.message, () => loadStore());
  }
}

async function openTab(name) {
  tab = name;
  for (const b of document.querySelectorAll("[data-tab]")) {
    if (b.dataset.tab === name) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  }
  window.scrollTo(0, 0);
  showLoading();
  try {
    if (name === "store") {
      [me, favorites] = await Promise.all([api("GET", "/me"), api("GET", "/favorites")]);
      if (tab === name) await openStore();
      return;
    }
    catalog ||= await api("GET", "/catalog");
    if (!catalog.length) {
      catalog = null;
      throw new Error("Каталог скинов временно недоступен. Попробуйте через несколько минут.");
    }
    if (tab === name) showList();
  } catch (e) {
    if (tab === name) showMessage("Раздел не открылся", e.message, () => openTab(name));
  }
}

const wall = getComputedStyle(document.documentElement).getPropertyValue("--wall").trim();
if (tg?.initData) {
  tg.setHeaderColor?.(wall);
  tg.setBackgroundColor?.(wall);
}
for (const button of document.querySelectorAll("[data-tab]")) {
  button.addEventListener("click", () => openTab(button.dataset.tab));
}
sheet.addEventListener("click", (event) => { if (event.target === sheet) sheet.close(); });
sheet.addEventListener("close", () => { if (tab === "favorites") showList(); });
tg?.ready?.();
tg?.expand?.();
openTab("store");
