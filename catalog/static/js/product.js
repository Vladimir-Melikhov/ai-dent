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

function renderProduct(product) {
  const root = document.getElementById("product-root");
  if (!root) return;

  const images = collectImages(product);
  const mainImage = images[0] ? getImage(images[0]) : "";
  const inStock = Number(product.stock_qty) > 0;

  const stock = inStock
    ? `<span class="product-stock">В наличии</span>`
    : `<span class="product-stock product-stock--out">Под заказ</span>`;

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

        <div class="product-hero__bottom">
          <div class="product-price">${product.price_rub != null ? formatPrice(product.price_rub) : "Цена по запросу"}</div>
          ${product.currency && product.currency !== "RUB" ? `<div class="product-price-source">${product.currency} ${Number(product.price).toLocaleString("ru-RU")} · по курсу ЦБ</div>` : ""}
          ${stock}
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

  /* ---- Кнопка "В корзину" — и для товара «Под заказ»: его оформляют так же, срок поставки уточняет менеджер ---- */
  const buyBtn = root.querySelector(".product-buy");
  if (buyBtn) {
    const label = buyBtn.querySelector(".product-buy__label");
    buyBtn.addEventListener("click", async () => {
      if (buyBtn.disabled) return;
      buyBtn.disabled = true;
      try {
        if (window.addToCart) {
          await window.addToCart(Number(buyBtn.dataset.productId), 1);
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
    renderProduct(product);
  } catch (error) {
    console.error("Product loading error:", error);
    renderError();
  }
}

loadProduct();