function getCookie(name) {
    const m = document.cookie.match(new RegExp("(^| )" + name + "=([^;]+)"));
    return m ? m[2] : "";
  }
  
  async function post(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": getCookie("csrftoken"),
      },
      body: JSON.stringify(body),
    });
    return res.json();
  }
  
  function fmt(v) { return v == null ? "цена по запросу" : Number(v).toLocaleString("ru-RU") + " ₽"; }
  function escapeHTML(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }
  function img(path) { return path ? (path.startsWith("/") ? path : `/media/${path}`) : ""; }
  
  const drawer = document.getElementById("drawer");
  const paneCart = document.getElementById("pane-cart");
  const paneFav = document.getElementById("pane-fav");
  const paneOrders = document.getElementById("pane-orders");
  const foot = document.getElementById("drawer-foot");
  const paneQuotes = document.getElementById("pane-quotes");
  const tabQuotes = document.getElementById("tab-quotes");
  const tabOrders = document.getElementById("tab-orders");

  function open() { drawer.hidden = false; loadCart(); }
  function close() { drawer.hidden = true; }
  
  document.getElementById("cart-open").addEventListener("click", open);

  // Телефон и планшет: сердце и сумка в шапке, кнопки в меню (sitemenu.js) — панель сразу на нужной вкладке
  window.openDrawer = (tab) => { drawer.hidden = false; switchTab(tab); };
  document.getElementById("drawer-x").addEventListener("click", close);
  document.getElementById("drawer-close").addEventListener("click", close);
  
  document.getElementById("tab-cart").addEventListener("click", () => switchTab("cart"));
  document.getElementById("tab-fav").addEventListener("click", () => switchTab("fav"));
  if (tabOrders) tabOrders.addEventListener("click", () => switchTab("orders"));
  if (tabQuotes) tabQuotes.addEventListener("click", () => switchTab("quotes"));
  
  // Пустой экран — крупный заголовок, текст со ссылками, «Подобрали для вас» и кнопка в каталог
  const EMPTY = {
    cart: { title: "В корзине<br><strong>ничего нет…</strong>", suggest: true,
      text: 'Загляните в <a href="/catalog/">каталог</a> или спросите <a href="#" data-open-chat>ИИ-консультанта</a> — он подберёт оборудование под вашу задачу' },
    fav: { title: "В избранном<br><strong>пока пусто…</strong>", suggest: true,
      text: 'Нажмите на сердце на карточке товара — он сохранится здесь. Или загляните в <a href="/catalog/">каталог</a>' },
    orders: { title: "Заказов<br><strong>пока нет…</strong>", suggest: false,
      text: "Здесь будут ваши заказы, счета и оплата по СБП" },
    quotes: { title: "КП<br><strong>пока нет…</strong>", suggest: false,
      text: 'Попросите <a href="#" data-open-chat>ИИ-консультанта</a> подготовить коммерческое предложение — оно сохранится здесь' },
  };
  function emptyState(kind) {
    const e = EMPTY[kind];
    return `<div class="drawer__empty">
      <h3 class="drawer__empty-title">${e.title}</h3>
      <p class="drawer__empty-text">${e.text}</p>
      ${e.suggest ? '<div class="drawer-suggest" data-suggest-box hidden><h4 class="drawer-suggest__title">Подобрали <strong>для вас</strong></h4><div class="drawer-suggest__row"></div></div>' : ""}
      <a class="drawer__empty-btn" href="/catalog/">Перейти в каталог</a>
    </div>`;
  }

  // «Подобрали для вас»: товары «Топ продаж» из админки, а если их нет — подборка владельца (сервер решает сам)
  let suggestCache = null;
  async function loadSuggestions() {
    if (suggestCache) return suggestCache;
    try {
      const res = await fetch("/cart/suggest/");
      suggestCache = res.ok ? (await res.json()).items || [] : [];
    } catch (e) { suggestCache = []; }
    return suggestCache;
  }
  async function fillSuggestions(pane) {
    const box = pane.querySelector("[data-suggest-box]");
    if (!box) return;
    const [items, favIds] = await Promise.all([loadSuggestions(), loadFavIds()]);
    if (!items.length || !box.isConnected) return;
    box.querySelector(".drawer-suggest__row").innerHTML = items.map(p => `
      <div class="drawer-suggest__card">
        <a class="drawer-suggest__link" href="/product/${encodeURIComponent(p.slug)}/">
          <span class="drawer-suggest__img">${p.image ? `<img src="${img(p.image)}" alt="" loading="lazy">` : ""}</span>
          <span class="drawer-suggest__cat">${escapeHTML(p.category)}</span>
          <span class="drawer-suggest__name">${escapeHTML(p.name)}</span>
          <span class="drawer-suggest__price">${fmt(p.price)}</span>
        </a>
        <button class="drawer-suggest__fav${favIds.has(p.id) ? " is-active" : ""}" type="button" data-pid="${p.id}"
                aria-label="В избранное" aria-pressed="${favIds.has(p.id)}">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20.5s-7.5-4.6-9.3-9.2C1.4 8 3.4 4.5 7 4.5c2 0 3.6 1.1 5 3 1.4-1.9 3-3 5-3 3.6 0 5.6 3.5 4.3 6.8-1.8 4.6-9.3 9.2-9.3 9.2z"/></svg>
        </button>
      </div>`).join("");
    box.hidden = false;
  }
  async function loadFavIds() {
    try {
      const res = await fetch("/accounts/shortlist/ids/");
      return new Set(res.ok ? (await res.json()).product_ids || [] : []);
    } catch (e) { return new Set(); }
  }
  // сердце на карточке подборки: добавить или убрать из избранного сразу; в «Избранном» товар тут же появляется списком
  drawer.addEventListener("click", async (e) => {
    const btn = e.target.closest(".drawer-suggest__fav");
    if (!btn || btn.disabled) return;
    e.preventDefault();
    btn.disabled = true;
    try {
      const data = await post("/accounts/shortlist/toggle/", { product_id: Number(btn.dataset.pid) });
      btn.classList.toggle("is-active", !!data.active);
      btn.setAttribute("aria-pressed", String(!!data.active));
      document.querySelectorAll(`.product-card__fav[data-product-id="${btn.dataset.pid}"]`)
        .forEach(b => b.classList.toggle("is-active", !!data.active));
      if (data.active && btn.closest("#pane-fav")) loadFav();
    } catch (err) { /* сеть — сердце остаётся как было */ }
    btn.disabled = false;
  });
  // ссылка «ИИ-консультант» в пустом экране — закрыть панель и открыть чат
  drawer.addEventListener("click", (e) => {
    const link = e.target.closest("[data-open-chat]");
    if (!link) return;
    e.preventDefault();
    close();
    document.getElementById("chat-open")?.click();
  });

  function switchTab(tab) {
    document.querySelectorAll(".drawer__tab").forEach(t => t.classList.toggle("is-active", t.dataset.tab === tab));
    paneCart.hidden = tab !== "cart";
    paneFav.hidden = tab !== "fav";
    if (paneOrders) paneOrders.hidden = tab !== "orders";
    if (paneQuotes) paneQuotes.hidden = tab !== "quotes";
    foot.hidden = tab !== "cart";
    if (tab === "cart") loadCart();
    else if (tab === "orders") loadOrders();
    else if (tab === "quotes") loadQuotes();
    else loadFav();
  }
  
  async function loadCart() {
    const res = await fetch("/cart/");
    const data = await res.json();
    updateBadge(data.count);
    if (!data.items.length) {
      paneCart.innerHTML = emptyState("cart");
      fillSuggestions(paneCart);
      foot.hidden = true;
      return;
    }
    foot.hidden = false;
    paneCart.innerHTML = data.items.map(it => `
      <div class="drawer-item" data-id="${it.id}">
        <div class="drawer-item__img">${it.image ? `<img src="${img(it.image)}" alt="">` : ""}</div>
        <div class="drawer-item__info">
          <div class="drawer-item__brand">${escapeHTML(it.brand)}</div>
          <div class="drawer-item__name">${escapeHTML(it.name)}</div>
          <div class="drawer-item__price">${fmt(it.price)}</div>
        </div>
        <div class="drawer-item__controls">
          <span class="drawer-item__stepper">
            <button class="qty-btn" data-act="dec" type="button" aria-label="Меньше">−</button>
            <span class="qty">${it.quantity}</span>
            <button class="qty-btn" data-act="inc" type="button" aria-label="Больше">+</button>
          </span>
          <button class="drawer-item__del" data-act="del" type="button" aria-label="Удалить из корзины"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4.5 7h15M10 11v6M14 11v6M6.5 7l.8 12.2a1 1 0 0 0 1 .8h7.4a1 1 0 0 0 1-.8L17.5 7M9.5 7V4.8a.8.8 0 0 1 .8-.8h3.4a.8.8 0 0 1 .8.8V7"/></svg></button>
        </div>
      </div>`).join("");
    document.getElementById("cart-total").textContent = fmt(data.total);
    bindCartControls();
  }

  
  function bindCartControls() {
    paneCart.querySelectorAll(".drawer-item").forEach(row => {
      const id = Number(row.dataset.id);
      const qty = () => Number(row.querySelector(".qty").textContent);
      row.querySelector('[data-act="inc"]').onclick = async () => {
        await post("/cart/update/", { item_id: id, quantity: qty() + 1 }); loadCart();
      };
      row.querySelector('[data-act="dec"]').onclick = async () => {
        await post("/cart/update/", { item_id: id, quantity: qty() - 1 }); loadCart();
      };
      row.querySelector('[data-act="del"]').onclick = async () => {
        await post("/cart/remove/", { item_id: id }); loadCart();
      };
    });
  }
  
  async function loadFav() {
    const res = await fetch("/accounts/shortlist/");
    const data = await res.json();
    if (!data.items.length) {
      paneFav.innerHTML = emptyState("fav");
      fillSuggestions(paneFav);
      return;
    }
    paneFav.innerHTML = data.items.map(it => `
      <div class="drawer-item drawer-item--fav" data-product-id="${it.product_id}">
        <div class="drawer-item__img">${it.image ? `<img src="${img(it.image)}" alt="">` : ""}</div>
        <div class="drawer-item__info">
          <div class="drawer-item__brand">${escapeHTML(it.brand)}</div>
          <a class="drawer-item__name" href="/product/${encodeURIComponent(it.slug)}/">${escapeHTML(it.name)}</a>
          <div class="drawer-item__price">${fmt(it.price)}</div>
        </div>
        <div class="drawer-item__actions">
          <button class="drawer-item__remove-fav" type="button" data-pid="${it.product_id}">Удалить</button>
          <button class="drawer-item__tocart" type="button" data-pid="${it.product_id}">В корзину</button>
        </div>
      </div>`).join("");
  
    paneFav.querySelectorAll(".drawer-item__remove-fav").forEach(btn => {
      btn.addEventListener("click", async (e) => {
        e.preventDefault(); e.stopPropagation();
        await post("/accounts/shortlist/toggle/", { product_id: Number(btn.dataset.pid) });
        const item = btn.closest(".drawer-item");
        if (item) item.remove();
        if (!paneFav.querySelector(".drawer-item")) {
          paneFav.innerHTML = emptyState("fav");
          fillSuggestions(paneFav);
        }
      });
    });
  
    paneFav.querySelectorAll(".drawer-item__tocart").forEach(btn => {
      btn.addEventListener("click", async (e) => {
        e.preventDefault(); e.stopPropagation();
        await post("/cart/add/", { product_id: Number(btn.dataset.pid), quantity: 1 });
        switchTab("cart");
      });
    });
  }
  
  async function loadOrders() {
    if (!paneOrders) return;
    const res = await fetch("/cart/orders/");
    const data = await res.json();
    if (!data.items.length) {
      paneOrders.innerHTML = emptyState("orders");
      return;
    }
    // Активные сверху, отменённые — бледные внизу (внутри групп — как пришли, новые первыми)
    const items = [...data.items.filter(o => o.status_code !== "cancelled"), ...data.items.filter(o => o.status_code === "cancelled")];
    paneOrders.innerHTML = items.map(o => `
      <div class="drawer-order drawer-order--${escapeHTML(o.status_code || "")}">
        <div class="drawer-order__row">
          <span class="drawer-order__number">${escapeHTML(o.number)}</span>
          <span class="drawer-order__date">${o.created_at}</span>
        </div>
        <div class="drawer-order__row">
          <span class="drawer-order__status drawer-order__status--${escapeHTML(o.status_code || "")}">${escapeHTML(o.status)}</span>
          <span class="drawer-order__total">${fmt(o.total)}</span>
        </div>
        ${itemNames(o)}
        <div class="drawer-order__row drawer-order__meta">
          <span class="drawer-order__count">${o.items_count} товар(ов)</span>
          <span class="drawer-order__links">
            ${o.invoice_url ? `<a class="drawer-order__invoice" href="${o.invoice_url}" target="_blank" rel="noopener">Скачать счёт</a>` : ""}
            ${o.pay_url ? `<a class="drawer-order__pay" href="${o.pay_url}" target="_blank" rel="noopener">Оплатить по СБП</a>` : ""}
          </span>
        </div>
      </div>`).join("");
  }

  // Первые товары заказа или КП — чтобы узнать его без номера; остальные — «и ещё N»
  function itemNames(x) {
    const names = x.item_names || [];
    if (!names.length) return "";
    const more = x.items_count > names.length ? `<li class="drawer-order__more">и ещё ${x.items_count - names.length}</li>` : "";
    return `<ul class="drawer-order__items">${names.map(n => `<li>${escapeHTML(n)}</li>`).join("")}${more}</ul>`;
  }

  async function loadQuotes() {
    if (!paneQuotes) return;
    const res = await fetch("/chat/quotes/");
    const data = await res.json();
    if (!data.items.length) {
      paneQuotes.innerHTML = emptyState("quotes");
      return;
    }
    paneQuotes.innerHTML = data.items.map(q => `
      <div class="drawer-order${q.expired ? " drawer-order--expired" : ""}">
        <div class="drawer-order__row">
          <span class="drawer-order__number">${escapeHTML(q.number)}</span>
          <span class="drawer-order__date">${q.created_at}</span>
        </div>
        <div class="drawer-order__row">
          <span class="drawer-order__status drawer-order__status--${q.expired ? "expired" : "valid"}">${escapeHTML(q.status)}</span>
          <span class="drawer-order__total">${fmt(q.total)}</span>
        </div>
        ${itemNames(q)}
        <div class="drawer-order__row drawer-order__meta">
          <span class="drawer-order__count">${q.items_count} товар(ов)</span>
          <a class="drawer-order__invoice" href="${q.url}" target="_blank" rel="noopener">Скачать PDF</a>
        </div>
      </div>`).join("");
  }

  function updateBadge(count) {
    // #cart-badge — у кнопки панели на компьютере; [data-cart-badge] — у сумки в шапке телефона и в меню
    [document.getElementById("cart-badge"), ...document.querySelectorAll("[data-cart-badge]")].forEach(badge => {
      if (!badge) return;
      if (count > 0) { badge.textContent = count; badge.hidden = false; }
      else badge.hidden = true;
    });
  }

  window.updateCartBadge = updateBadge;
  
  // optionIds — варианты установки GREEN DENT со страницы товара; без них — базовый вариант
  window.addToCart = async function (productId, quantity = 1, optionIds = null) {
    const body = { product_id: productId, quantity };
    if (Array.isArray(optionIds) && optionIds.length) body.option_ids = optionIds;
    const data = await post("/cart/add/", body);
    if (data.error) throw new Error(data.error);
    updateBadge(data.count);
  };
  
  (async () => {
    const res = await fetch("/cart/count/");
    const data = await res.json();
    updateBadge(data.count);
  })();

  // Корзину изменил консультант в чате
  document.addEventListener("cart:changed", () => {
    if (!drawer.hidden && !paneCart.hidden) loadCart();
  });

  document.getElementById("cart-checkout").addEventListener("click", () => {
    window.location.href = "/checkout/";
  });

  // «Удалить аккаунт» — в меню телефона и в подвале сайта
  document.querySelectorAll("[data-account-delete]").forEach(btn => btn.addEventListener("click", async () => {
    if (!confirm("Удалить аккаунт? Это действие необратимо.")) return;
    const data = await post("/accounts/delete/", {});
    if (data.ok) window.location.href = data.redirect || "/";
  }));