// Окно условия: «Бренд или категория» / «Конкретный товар» и «Входная цена и РРЦ» / «Скидка от РРЦ» —
// показываются только нужные поля. Входная цена и РРЦ бывают только у товара: для бренда или категории — скидка.
(() => {
  const form = document.querySelector('[data-terms-form]');
  if (!form) return;
  const el = form.elements;

  function sync() {
    const scope = el.scope.value;
    const productOnly = form.querySelector('[data-kind="prices"] input');
    productOnly.disabled = scope !== 'product';
    if (scope !== 'product' && el.kind.value === 'prices') el.kind.value = 'discount';
    form.querySelectorAll('[data-scope]').forEach((node) => { node.hidden = node.dataset.scope !== scope; });
    form.querySelectorAll('[data-kind-field]').forEach((node) => { node.hidden = node.dataset.kindField !== el.kind.value; });
  }

  // окно заполняет panel.js (новое или правка) — после него выставляем «на что» по выбранному товару
  document.addEventListener('click', (event) => {
    if (!event.target.closest('[data-new],[data-edit]')) return;
    setTimeout(() => { el.scope.value = el.product.value ? 'product' : 'group'; sync(); });
  });
  form.addEventListener('change', (event) => { if (['scope', 'kind'].includes(event.target.name)) sync(); });
  form.addEventListener('submit', () => {
    // лишнее не уходит: у условия на бренд или категорию товара нет, у товара бренд и категория — его собственные
    if (el.scope.value === 'product') { el.brand.value = ''; el.category.value = ''; } else el.product.value = '';
    form.querySelector('[data-kind="prices"] input').disabled = false;
  });
  sync();
})();
