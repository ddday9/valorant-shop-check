const tg = window.Telegram?.WebApp;
const view = document.getElementById("view");
const REGIONS = {
  eu: "Европа", na: "Северная Америка", ap: "Азия и Океания",
  kr: "Корея", latam: "Латинская Америка", br: "Бразилия",
};
const DAY = 86400;
const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "Europe/Moscow";
let me = null;
let timer = 0;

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

function picture(src) {
  if (!src) return null;
  const img = el("img", { src, alt: "", loading: "lazy", decoding: "async" });
  img.addEventListener("error", () => img.remove());
  return img;
}

function skin(item) {
  const li = el("li", {}, el("h3", { className: "name", textContent: item.name }), picture(item.icon));
  li.dataset.tier = item.tier?.key || "";
  const cost = el("p", { className: "cost" }, el("span", { className: "price", textContent: vp(item.price) }));
  const tier = el("span", { className: "tier", textContent: item.tier?.name || "" });
  if (item.discount) {
    tier.textContent = `−${item.discount}% `;
    tier.append(el("s", { textContent: num(item.base_price) }));
  }
  cost.append(tier);
  li.append(cost);
  return li;
}

// --- экраны ---

function showLogin(reason) {
  const slot = show("t-login");
  if (reason) { slot("reason").textContent = reason; slot("reason").hidden = false; }
  const form = view.querySelector("form");
  const input = form.querySelector("textarea");
  const submit = form.querySelector("[type=submit]");

  on("open", async () => {
    try {
      const { url } = await api("POST", "/link/start");
      tg?.openLink ? tg.openLink(url) : window.open(url, "_blank", "noopener");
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
  const rack = el("ul", { className: "rack loading" }, ...Array.from({ length: 4 }, () => el("li")));
  view.replaceChildren(rack);
}

function showStore(store) {
  const slot = show("t-store");
  slot("wallet").textContent = store.wallet ? vp(store.wallet.vp) : "";
  slot("skins").append(...store.skins.map(skin));
  slot("notice").hidden = me.active;
  if (store.night_market) {
    slot("night").hidden = false;
    slot("night-left").textContent = left(store.night_market.expire_at);
    slot("night-items").append(...store.night_market.items.map(skin));
  }
  if (store.bundles.length) {
    slot("bundles-wrap").hidden = false;
    slot("bundles").append(...store.bundles.map((b) =>
      el("li", {}, picture(b.image), el("div", { className: "cap" },
        el("h3", { className: "name", textContent: b.name }),
        el("span", { className: "price", textContent: vp(b.price) }),
        el("small", { textContent: left(b.expire_at) })))));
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
    if (!(await confirmBox("Отключить аккаунт? Ключ доступа и настройки будут удалены."))) return;
    try { me = await api("DELETE", "/account"); showLogin(); } catch (e) { fail(slot, e); }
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
    showStore(await api("GET", "/store" + (force ? "?force=true" : "")));
  } catch (e) {
    if (e.code === "session_expired") return showLogin(e.message);
    if (e.code === "region_unknown" || e.code === "shop_not_found") return showRegion();
    showMessage("Магазин не загрузился", e.message, () => loadStore());
  }
}

async function start() {
  showLoading();
  try {
    me = await api("GET", "/me");
    await openStore();
  } catch (e) {
    showMessage("Приложение не открылось", e.message, start);
  }
}

function applyTheme() {
  document.documentElement.dataset.scheme =
    tg?.initData ? tg.colorScheme : matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  if (!tg?.initData) return;
  const wall = getComputedStyle(document.documentElement).getPropertyValue("--wall").trim();
  tg.setHeaderColor?.(wall);
  tg.setBackgroundColor?.(wall);
}

applyTheme();
tg?.onEvent?.("themeChanged", applyTheme);
tg?.ready?.();
tg?.expand?.();
start();
