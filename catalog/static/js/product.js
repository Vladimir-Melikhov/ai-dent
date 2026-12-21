import { fetchProduct, formatPrice, imageUrl } from "./api.js";

function escapeHTML(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function getImage(path) {
  if (!path) return "";
  return imageUrl(path);
}

function collectImages(product) {
  const list = [];

  const primary = product.primary_image_path || product.image || product.primary_image;
  if (primary) list.push(primary);

  const sources = [
    product.images,
    product.gallery,
    product.media,
    product.photos,
    product.image_list,
  ];

  sources.forEach((src) => {
    if (!src) return;
    if (Array.isArray(src)) {
      src.forEach((item) => {
        const path =
          typeof item === "string"
            ? item
            : item?.path || item?.url || item?.image || item?.src || "";
        if (path && !list.includes(path)) list.push(path);
      });
    }
  });

  return list.filter(Boolean);
}

function splitValue(v) {
  const s = String(v ?? "");
  if (s.includes(",") && s.length > 40) {
    return `<ul class="gb-list">${s
      .split(",")
      .map((x) => `<li>${escapeHTML(x.trim())}</li>`)
      .join("")}</ul>`;
  }
  return escapeHTML(s);
}

function normalizeList(data) {
  if (!data) return [];
  if (typeof data === "string") {
    try {
      data = JSON.parse(data);
    } catch {
      return data.trim() ? [{ label: data }] : [];
    }
  }
  if (Array.isArray(data)) {
    return data
      .map((item) => {
        if (item == null) return null;
        if (typeof item === "string") return { label: item, value: "" };
        return {
          label: item.label ?? item.key ?? item.name ?? item.title ?? item.text ?? "",
          value: item.value ?? item.val ?? item.description ?? "",
        };
      })
      .filter((x) => x && (x.label || x.value));
  }
  if (typeof data === "object") {
    return Object.entries(data).map(([label, value]) => {
      if (Array.isArray(value)) {
        return { label, value: value.join(", ") };
      }
      return { label, value: value == null ? "" : String(value) };
    });
  }
  return [];
}

function headHTML(block) {
  if (!block.title && !block.subtitle) return "";
  return `
    <div class="gb-head">
      ${block.subtitle ? `<span class="gb-eyebrow">${escapeHTML(block.subtitle)}</span>` : ""}
      ${block.title ? `<h2 class="gb-title" style="font-style: italic; font-weight: 300; font-size: 2.4rem; letter-spacing: -0.04em; line-height: 1.1;">${escapeHTML(block.title)}</h2>` : ""}
    </div>
  `;
}

function bodyHTML(block) {
  if (!block.body) return "";
  return `<p class="gb-text">${escapeHTML(block.body)}</p>`;
}

function videoHTML(block) {
  if (!block.video_url) return "";
  return `
    <a class="gb-video" href="${escapeHTML(block.video_url)}" target="_blank" rel="noopener">
      <span class="gb-video__ic">▶</span>
      <span>Смотреть видео</span>
    </a>
  `;
}

function imageHTML(block, alt) {
  const img = getImage(block.image);
  if (!img) return "";
  return `
    <div class="gb-two__img" data-zoom="${img}" role="button" tabindex="0" aria-label="Открыть картинку крупно">
      <img src="${img}" alt="${escapeHTML(alt || block.title || "")}" loading="lazy">
      <span class="gb-zoom-ic" aria-hidden="true"></span>
    </div>
  `;
}

function featsHTML(items) {
  if (!items.length) return "";
  return `
    <div class="gb-feats">
      ${items
        .map(
          (item) => `
        <div class="gb-feat">
          <span class="gb-feat__dot"></span>
          <span class="gb-feat__label">${escapeHTML(item.label || item.value)}</span>
        </div>`
        )
        .join("")}
    </div>
  `;
}

function rowsHTML(items) {
  if (!items.length) return "";
  const hasValues = items.some((r) => r.value);
  if (!hasValues) return featsHTML(items);

  return `
    <div class="gb-rows">
      ${items
        .map(
          (row) => `
        <div class="gb-row">
          <div class="gb-row__key">${escapeHTML(row.label)}</div>
          <div class="gb-row__val">${splitValue(row.value)}</div>
        </div>`
        )
        .join("")}
    </div>
  `;
}

function wrapGlass(inner, extraClass = "") {
  return `
    <div class="gb ${extraClass}">
      <div class="gb__inner">${inner}</div>
    </div>
  `;
}

/* Все блоки выглядят одинаково: тип блока — только подпись в админке.
   Текст (заголовок, текст, список, видео) слева, картинка справа; на телефоне картинка под текстом. */
function renderBlock(block) {
  if (!block) return "";

  const items = normalizeList(block.data);
  const head = headHTML(block);
  const body = bodyHTML(block);
  const video = videoHTML(block);
  const img = imageHTML(block);

  // Пустой блок (ни заголовка, ни текста, ни картинки, ни видео, ни списка) — пустая стеклянная полоса, не выводим
  if (!head && !body && !video && !img && !items.length) return "";

  const content = `${head}${body}${rowsHTML(items)}${video}`;
  if (!img) return wrapGlass(content);
  return wrapGlass(`
    <div class="gb-two">
      <div class="gb-two__text">${content}</div>
      ${img}
    </div>
  `);
}

/* ---- Установка GREEN DENT: подача и обивка с доплатой; первый вариант в группе — базовый ---- */
function renderVariants(product) {
  const groups = (Array.isArray(product.variants) ? product.variants : []).filter(
    (g) => Array.isArray(g.options) && g.options.length
  );
  if (!groups.length || product.price_rub == null) return "";
  const base = Number(product.price_rub);
  // «мягкая обивка» в группе «Обивка» → «Мягкая»; одна группа — на чипе полная цена, несколько — доплата
  const label = (text, group) => {
    const full = String(text || "");
    const short = full.replace(new RegExp(`\\s*${group.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*`, "i"), " ").trim();
    const s = short || full;
    return s.charAt(0).toUpperCase() + s.slice(1);
  };
  const single = groups.length === 1;
  return `
    <div class="product-variants">
      ${groups
        .map(
          (g) => `
        <div class="product-variants__group" role="group" aria-label="${escapeHTML(g.name)}">
          <div class="product-variants__name">${escapeHTML(g.name)}</div>
          <div class="product-variants__opts">
            ${g.options
              .map((o, i) => {
                const delta = Number(o.price_delta_rub) || 0;
                return `
              <button type="button" class="product-variants__btn${i === 0 ? " is-active" : ""}"
                data-id="${Number(o.id)}" data-delta="${delta}" data-group="${escapeHTML(g.name)}"
                data-value="${escapeHTML(o.value)}" aria-pressed="${i === 0}">
                <span>${escapeHTML(label(o.value, g.name))}</span>
                ${single
                  ? `<span class="product-variants__delta">${formatPrice(Math.round((base + delta) * 100) / 100)}</span>`
                  : delta > 0 ? `<span class="product-variants__delta">+${formatPrice(delta)}</span>` : ""}
              </button>`;
              })
              .join("")}
          </div>
        </div>`
        )
        .join("")}
    </div>
  `;
}

/* Клик по варианту — цена на странице сразу с доплатой; выбранные id уходят в корзину с кнопки */
function initVariants(root, product) {
  const box = root.querySelector(".product-variants");
  const priceEl = root.querySelector(".product-price");
  const buyBtn = root.querySelector(".product-buy");
  if (!box || !priceEl || !buyBtn) return;
  const base = Number(product.price_rub);
  const update = () => {
    const picked = [...box.querySelectorAll(".product-variants__btn.is-active")];
    const extra = picked.reduce((sum, b) => sum + (Number(b.dataset.delta) || 0), 0);
    priceEl.textContent = formatPrice(Math.round((base + extra) * 100) / 100);
    buyBtn.dataset.optionIds = picked.map((b) => b.dataset.id).join(",");
  };
  box.querySelectorAll(".product-variants__group").forEach((group) => {
    group.querySelectorAll(".product-variants__btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        group.querySelectorAll(".product-variants__btn").forEach((b) => {
          b.classList.toggle("is-active", b === btn);
          b.setAttribute("aria-pressed", String(b === btn));
        });
        update();
      });
    });
  });
  update();
}

/* ---- Установки GreenMED: цвета обивки с фото производителя — только для показа, на цену и корзину не влияют ---- */
const UNIT_COLORS_URL = "/static/data/greenmed-colors.json";
const unitColorSrc = (slug, image) => `/static/img/greenmed/${encodeURIComponent(slug)}/${encodeURIComponent(image)}.webp`;

async function fetchUnitColors(product) {
  if (product?.brand?.name !== "GreenMED") return null;
  try {
    const response = await fetch(UNIT_COLORS_URL);
    if (!response.ok) return null;
    const data = await response.json();
    const entry = data?.products?.[product.slug];
    return entry && Array.isArray(entry.sets) && entry.sets.length ? entry : null;
  } catch {
    return null; // палитры нет — карточка как обычно
  }
}

// Набор цветов под выбранную обивку: по чипу «Обивка», без выбора — первый набор
function activeColorSet(root, colors) {
  const chip = root.querySelector('.product-variants__btn.is-active[data-group="Обивка"]');
  const value = chip ? chip.dataset.value : "";
  return colors.sets.find((s) => s.upholstery === value) || colors.sets[0];
}

function renderUnitColors(product, colors, showDefault) {
  if (!colors) return "";
  return `
    <div class="unit-colors">
      <div class="product-variants__name">Цвет</div>
      ${colors.sets
        .map(
          (set, k) => `
        <div class="unit-colors__set" data-upholstery="${escapeHTML(set.upholstery)}"${k === 0 ? "" : " hidden"}>
          ${set.colors
            .map(
              (c, i) => `
            <button type="button" class="unit-colors__dot${showDefault && c.image === colors.default ? " is-active" : ""}"
              style="--dot:${/^#[0-9A-F]{6}$/i.test(c.hex) ? c.hex : "#ccc"}" data-image="${escapeHTML(c.image)}"
              data-src="${unitColorSrc(product.slug, c.image)}" aria-label="Цвет ${i + 1}"></button>`
            )
            .join("")}
        </div>`
        )
        .join("")}
      <div class="unit-colors__note">Цвет — на выбор, на цену не влияет</div>
    </div>
  `;
}

// «мягкая обивка» → «Мягкая»: слово «Обивка» уже стоит подписью строки
const upholsteryWord = (value) => {
  const word = String(value || "").replace(/\s*обивка\s*/i, " ").trim() || String(value || "");
  return word.charAt(0).toUpperCase() + word.slice(1);
};

// Выбор перед ценой: обивка с точной ценой и цвета, без подложки. Нет ни того ни другого — ничего
function renderUnitConfig(product, colors) {
  const variants = renderVariants(product);
  const only = !variants && colors && colors.sets.length === 1 ? colors.sets[0].upholstery : "";
  const fixed = only
    ? `<div class="product-variants__group product-config__fixed">
        <div class="product-variants__name">Обивка</div>
        <span class="product-config__tag">${escapeHTML(upholsteryWord(only))}</span>
      </div>`
    : "";
  const palette = renderUnitColors(product, colors, true);
  if (!variants && !fixed && !palette) return "";
  return `<div class="product-config">${variants}${fixed}${palette}</div>`;
}

function initUnitColors(root, colors) {
  const box = root.querySelector(".unit-colors");
  if (!box || !colors) return;
  const visual = root.querySelector(".product-hero__visual");
  const show = (dot) => {
    let img = root.querySelector("#product-main-image");
    if (!img && visual) {
      img = document.createElement("img");
      img.className = "product-hero__image";
      img.id = "product-main-image";
      visual.appendChild(img);
    }
    if (img) img.src = dot.dataset.src;
    box.querySelectorAll(".unit-colors__dot").forEach((d) => d.classList.toggle("is-active", d === dot));
    root.querySelectorAll(".product-thumb").forEach((t) => t.classList.remove("is-active"));
  };
  const syncSet = () => {
    const set = activeColorSet(root, colors);
    const wasColor = box.querySelector(".unit-colors__dot.is-active");
    let visible = null;
    box.querySelectorAll(".unit-colors__set").forEach((el) => {
      el.hidden = el.dataset.upholstery !== set.upholstery;
      if (!el.hidden) visible = el;
    });
    // показывали фото цвета — после смены обивки фото цвета из нового набора
    if (wasColor && visible && !visible.contains(wasColor)) {
      const dots = [...visible.querySelectorAll(".unit-colors__dot")];
      show(dots.find((d) => d.dataset.image === colors.default) || dots[0]);
    }
  };
  box.addEventListener("click", (event) => {
    const dot = event.target.closest(".unit-colors__dot");
    if (dot) show(dot);
  });
  root.querySelectorAll(".product-variants__btn").forEach((btn) => btn.addEventListener("click", syncSet));
  root.querySelectorAll(".product-thumb").forEach((thumb) =>
    thumb.addEventListener("click", () => box.querySelectorAll(".unit-colors__dot").forEach((d) => d.classList.remove("is-active")))
  );
  syncSet();
}

function renderContentBlocks(blocks) {
  if (!Array.isArray(blocks) || !blocks.length) return "";
  return blocks.map(renderBlock).filter(Boolean).join("");
}

function renderProductCharacteristics(characteristics) {
  if (!characteristics || typeof characteristics !== "object") return "";

  const groups = Object.entries(characteristics).filter(
    ([, val]) =>
      val != null &&
      (Array.isArray(val) ? val.length > 0 : String(val).trim() !== "")
  );

  if (!groups.length) return "";

  const body = groups
    .map(([title, val]) => {
      const items = Array.isArray(val)
        ? val.map((x) => String(x).trim()).filter(Boolean)
        : [String(val).trim()].filter(Boolean);

      if (!items.length) return "";

      const listItems = items
        .map((item) => `<li>${escapeHTML(item)}</li>`)
        .join("");

      return `
        <div class="gb-char-group">
          <h3 class="gb-char-group__title">${escapeHTML(title)}</h3>
          <ul class="gb-list">${listItems}</ul>
        </div>
      `;
    })
    .filter(Boolean)
    .join("");

  if (!body) return "";

  return wrapGlass(
    `
    <div class="gb-head">
      <span class="gb-eyebrow">Характеристики</span>
      <h2 class="gb-title" style="font-style: italic; font-weight: 500; font-size: 2.1rem; letter-spacing: -0.02em; line-height: 1.15;">Главное о товаре</h2>
    </div>
    <div class="gb-char-groups">
      ${body}
    </div>
  `,
    "gb--chars"
  );
}

/* ---- Блок «Поле обзора»: общий на все лупы, включается галочкой у товара ---- */
function zoomNumber(zoom) {
  const m = String(zoom).replace(",", ".").match(/\d+(?:\.\d+)?/);
  return m ? parseFloat(m[0]) : 1;
}

/* Поле обзора в мм: у диапазона «120–130 мм» берём середину; нет значения — null */
function fieldNumber(field) {
  const nums = (String(field || "").replace(/,/g, ".").match(/\d+(?:\.\d+)?/g) || []).map(parseFloat);
  return nums.length ? nums.reduce((a, b) => a + b, 0) / nums.length : null;
}

/* Снимок челюсти jaw.webp — рендер 3D-модели с поворотом 35° вбок, центр у клыка, кадр JAW_SPAN мм модели
   (единица ≈ 1 мм, передний зуб модели ≈ 6 мм). Охват круга = SPAN_BASE + SPAN_PER_FIELD × поле обзора:
   при ~3× (поле ~110 мм) в круге 3–4 передних зуба, как видит врач.
   Калибровка и перерендер снимка — docs/калибровка-увеличений.pdf, scripts/jaw-render/ */
const JAW_SPAN = 36;
const SPAN_BASE = 0;
const SPAN_PER_FIELD = 0.2;

function renderLoupeDemo(product) {
  const demo = product.loupe_showcase;
  if (!demo || !demo.brands || !demo.brands.length) return "";
  return wrapGlass(
    `
    <div class="gb-head">
      <span class="gb-eyebrow">Поле обзора</span>
      <h2 class="gb-title" style="font-style: italic; font-weight: 500; font-size: 2.1rem; letter-spacing: -0.02em; line-height: 1.15;">Как это выглядит</h2>
    </div>
    <div class="ld">
      <div class="ld__brands"></div>
      <div class="ld__models"></div>
      <div class="ld__zooms"></div>
      <div class="ld__stage">
        <div class="ld__lens"><img class="ld__jaw" src="/static/img/jaw.webp" alt="" loading="lazy"></div>
        <div class="ld__info"></div>
      </div>
    </div>
  `,
    "gb--demo"
  );
}

function initLoupeDemo(root, product) {
  const box = root.querySelector(".ld");
  if (!box) return;
  const brands = product.loupe_showcase.brands;
  const own = brands.findIndex((b) => b.loupes.some((l) => l.slug === product.slug));
  const state = { brand: Math.max(own, 0), model: 0, zoom: 0 };
  if (own >= 0) state.model = brands[own].loupes.findIndex((l) => l.slug === product.slug);

  const btn = (label, active, i) =>
    `<button type="button" class="ld__btn${active ? " is-active" : ""}" data-i="${i}">${escapeHTML(label)}</button>`;

  function draw() {
    const brand = brands[state.brand];
    const loupe = brand.loupes[state.model];
    const zoom = loupe.zooms[state.zoom];
    box.querySelector(".ld__brands").innerHTML =
      brands.length > 1 ? brands.map((b, i) => btn(b.name, i === state.brand, i)).join("") : "";
    box.querySelector(".ld__models").innerHTML =
      brand.loupes.length > 1 ? brand.loupes.map((l, i) => btn(l.name, i === state.model, i)).join("") : "";
    box.querySelector(".ld__zooms").innerHTML = loupe.zooms.map((z, i) => btn(z.zoom, i === state.zoom, i)).join("");
    // Охват круга — по полю обзора (нет поля — оценка по кратности: ≈ 330 мм / увеличение, 3× → 110 мм)
    const field = fieldNumber(zoom.field) || 330 / zoomNumber(zoom.zoom);
    const scale = Math.max(1, JAW_SPAN / Math.max(1, SPAN_BASE + field * SPAN_PER_FIELD));
    box.querySelector(".ld__jaw").style.transform = `scale(${scale.toFixed(3)})`;
    box.querySelector(".ld__info").innerHTML = `
      <a class="ld__name" href="/product/${encodeURIComponent(loupe.slug)}/">${escapeHTML(loupe.name)} →</a>
      <div class="ld__row"><span>Увеличение</span><b>${escapeHTML(zoom.zoom)}</b></div>
      ${zoom.field ? `<div class="ld__row"><span>Поле обзора</span><b>${escapeHTML(zoom.field)}</b></div>` : ""}
      <p class="ld__note">Показано только поле обзора — увеличение и детализация здесь не видны.</p>`;
  }

  box.addEventListener("click", (e) => {
    const b = e.target.closest(".ld__btn");
    if (!b) return;
    const i = Number(b.dataset.i);
    const group = b.parentElement.classList;
    if (group.contains("ld__brands")) { state.brand = i; state.model = 0; state.zoom = 0; }
    else if (group.contains("ld__models")) { state.model = i; state.zoom = 0; }
    else state.zoom = i;
    draw();
  });
  draw();
}

/* ---- Картинка блока крупно: схему на телефоне можно рассмотреть ----
   Нажатие на картинку в окне — увеличить до исходного размера и двигать пальцем, ещё раз — обратно. */
function openImageViewer(src, alt) {
  const viewer = document.createElement("div");
  viewer.className = "img-viewer";
  viewer.innerHTML = `
    <div class="img-viewer__scroll"><img src="${src}" alt="${escapeHTML(alt || "")}"></div>
    <button type="button" class="img-viewer__close" aria-label="Закрыть">×</button>`;
  const scroll = viewer.querySelector(".img-viewer__scroll");
  const close = () => {
    viewer.remove();
    document.documentElement.classList.remove("img-viewer-open");
    document.removeEventListener("keydown", onKey);
  };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  viewer.addEventListener("click", (e) => {
    if (e.target.tagName !== "IMG") { close(); return; }
    const zoomed = viewer.classList.toggle("is-zoomed");
    if (zoomed) {
      scroll.scrollLeft = (scroll.scrollWidth - scroll.clientWidth) / 2;
      scroll.scrollTop = (scroll.scrollHeight - scroll.clientHeight) / 2;
    }
  });
  document.addEventListener("keydown", onKey);
  document.documentElement.classList.add("img-viewer-open");
  document.body.appendChild(viewer);
  viewer.querySelector(".img-viewer__close").focus();
}

function initImageZoom(root) {
  const open = (el) => openImageViewer(el.dataset.zoom, el.querySelector("img")?.alt);
  root.addEventListener("click", (e) => {
    const el = e.target.closest("[data-zoom]");
    if (el) open(el);
  });
  root.addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.matches("[data-zoom]")) {
      e.preventDefault();
      open(e.target);
    }
  });
}

/* ---- Длинное описание обрезано на 5 строках: кнопка «Читать полностью» ---- */
function initDescriptionToggle(root) {
  const desc = root.querySelector(".product-hero__description");
  if (!desc) return;
  const more = document.createElement("button");
  more.type = "button";
  more.className = "product-hero__more";
  more.textContent = "Читать полностью";
  desc.after(more);
  const check = () => {
    more.hidden = !desc.classList.contains("is-open") && desc.scrollHeight <= desc.clientHeight + 2;
  };
  more.addEventListener("click", () => {
    const opened = desc.classList.toggle("is-open");
    more.textContent = opened ? "Свернуть" : "Читать полностью";
  });
  check();
  if (document.fonts) document.fonts.ready.then(check);
  window.addEventListener("resize", check);
}

function renderProduct(product, colors = null) {
  const root = document.getElementById("product-root");
  if (!root) return;

  const images = collectImages(product);
  // установка GreenMED: первое фото — цвет по умолчанию, как на сайте производителя; своих фото нет — берём его из палитры
  const mainImage = images[0] ? getImage(images[0]) : colors ? unitColorSrc(product.slug, colors.default) : "";
  const parts = [];
  const fromChars = renderProductCharacteristics(product.characteristics);
  if (fromChars) parts.push(fromChars);

  const fromBlocks = renderContentBlocks(product.content_blocks);
  if (fromBlocks) parts.push(fromBlocks);

  const fromDemo = renderLoupeDemo(product);
  if (fromDemo) parts.push(fromDemo);

  const blocksHtml = parts.length
    ? `<div class="gb-wrap">${parts.join("")}</div>`
    : "";

  const thumbsHtml =
    images.length > 1
      ? `
      <div class="product-thumbs">
        ${images
          .map(
            (path, i) => `
          <div class="product-thumb ${i === 0 ? "is-active" : ""}" data-src="${getImage(path)}">
            <img src="${getImage(path)}" alt="" loading="lazy">
          </div>`
          )
          .join("")}
      </div>`
      : "";

  const tooth = root.querySelector(".product-page__tooth");

  root.innerHTML = `
    ${
      tooth
        ? tooth.outerHTML
        : `<div class="product-page__tooth"><img src="/static/img/teeth.webp" alt=""></div>`
    }

    <section class="product-hero">
      <div class="product-hero__content">
        <div class="product-hero__eyebrow">
          ${escapeHTML(product.brand?.name || "")}
          ·
          ${escapeHTML(product.category?.name || "")}
        </div>

        <h1 class="product-hero__title">
          ${escapeHTML(product.name)}
        </h1>

        ${
          product.description
            ? `<p class="product-hero__description">${escapeHTML(product.description)}</p>`
            : ""
        }

        <div class="product-meta">
          ${product.sku ? `<span>Артикул ${escapeHTML(product.sku)}</span>` : ""}
          <span>${escapeHTML(product.brand?.name || "")}</span>
        </div>

        ${renderUnitConfig(product, colors)}

        <div class="product-hero__bottom">
          <div class="product-price">${product.price_rub != null ? formatPrice(product.price_rub) : "Цена по запросу"}</div>
          ${product.currency && product.currency !== "RUB" ? `<div class="product-price-source">${product.currency} ${Number(product.price).toLocaleString("ru-RU")} · по курсу ЦБ</div>` : ""}
        </div>

        <button
          type="button"
          class="product-buy"
          data-product-id="${product.id}"
        >
          <span class="product-buy__label">В корзину</span>
          <span class="product-buy__arrow">→</span>
        </button>
      </div>

      <div class="product-hero__visual-wrap">
        <div class="product-hero__visual">
          ${
            mainImage
              ? `<img class="product-hero__image" id="product-main-image" src="${mainImage}" alt="${escapeHTML(product.name)}">`
              : ""
          }
        </div>
        ${thumbsHtml}
      </div>
    </section>

    ${blocksHtml}
  `;

  initLoupeDemo(root, product);
  initVariants(root, product);
  initUnitColors(root, colors);
  initImageZoom(root);
  initDescriptionToggle(root);

  const mainImg = document.getElementById("product-main-image");
  const thumbs = root.querySelectorAll(".product-thumb");

  thumbs.forEach((thumb) => {
    thumb.addEventListener("click", () => {
      const src = thumb.dataset.src;
      if (mainImg && src) {
        mainImg.src = src;
        thumbs.forEach((t) => t.classList.remove("is-active"));
        thumb.classList.add("is-active");
      }
    });
  });

  /* ---- Кнопка "В корзину" ---- */
  const buyBtn = root.querySelector(".product-buy");
  if (buyBtn) {
    const label = buyBtn.querySelector(".product-buy__label");
    buyBtn.addEventListener("click", async () => {
      if (buyBtn.disabled) return;
      buyBtn.disabled = true;
      try {
        if (window.addToCart) {
          // Установка GREEN DENT — выбранные подача и обивка; у остальных товаров вариантов нет
          const optionIds = (buyBtn.dataset.optionIds || "").split(",").filter(Boolean).map(Number);
          await window.addToCart(Number(buyBtn.dataset.productId), 1, optionIds.length ? optionIds : null);
        }
        if (label) label.textContent = "Добавлено ✓";
        setTimeout(() => {
          if (label) label.textContent = "В корзину";
          buyBtn.disabled = false;
        }, 1400);
      } catch (error) {
        console.error("Ошибка добавления в корзину:", error);
        if (label) label.textContent = "Ошибка, попробуйте ещё";
        setTimeout(() => {
          if (label) label.textContent = "В корзину";
          buyBtn.disabled = false;
        }, 1400);
      }
    });
  }
}

function renderError() {
  const root = document.getElementById("product-root");
  if (!root) return;

  const tooth = root.querySelector(".product-page__tooth");

  root.innerHTML = `
    ${tooth ? tooth.outerHTML : ""}
    <div class="product-empty">
      <h1>Товар не найден</h1>
      <p>Возможно, товар был удалён или больше недоступен.</p>
    </div>
  `;
}

async function loadProduct() {
  const root = document.getElementById("product-root");
  if (!root) return;

  const slug = root.dataset.slug;
  if (!slug) {
    renderError();
    return;
  }

  try {
    const product = await fetchProduct(slug);
    if (!product) {
      renderError();
      return;
    }
    renderProduct(product, await fetchUnitColors(product));
  } catch (error) {
    console.error("Product loading error:", error);
    renderError();
  }
}

loadProduct();