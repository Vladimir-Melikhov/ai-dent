// Шапка и меню (все экраны): открыть/закрыть меню, поиск в шапке, переходы в корзину, вход
(function () {
  // Шапка в цвет сайта: наверху прозрачная, при прокрутке — дымчатая подложка (класс is-scrolled)
  var header = document.querySelector(".header");
  if (header) {
    var onScroll = function () { header.classList.toggle("is-scrolled", window.scrollY > 4); };
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();
  }

  // Сердце и сумка в шапке: панель сразу на нужной вкладке. Если drawer.js ещё не загрузился или в браузере
  // старая его версия — просто открываем панель, как кнопкой на компьютере
  function openDrawer(tab) {
    if (window.openDrawer) window.openDrawer(tab);
    else { var legacy = document.getElementById("cart-open"); if (legacy) legacy.click(); }
  }
  var bag = document.getElementById("bag-open");
  if (bag) bag.addEventListener("click", function () { openDrawer("cart"); });
  var fav = document.getElementById("fav-open");
  if (fav) fav.addEventListener("click", function () { openDrawer("fav"); });


  var menu = document.getElementById("sitemenu");
  var openBtn = document.getElementById("menu-open");
  if (!menu || !openBtn) return;
  var lastFocus = null;

  function open() {
    lastFocus = document.activeElement;
    menu.hidden = false;
    document.documentElement.classList.add("is-menu-open");
    openBtn.setAttribute("aria-expanded", "true");
    var closeBtn = menu.querySelector(".sitemenu__close");
    if (closeBtn) closeBtn.focus({ preventScroll: true });
  }

  function close() {
    if (menu.hidden) return;
    menu.hidden = true;
    document.documentElement.classList.remove("is-menu-open");
    openBtn.setAttribute("aria-expanded", "false");
    if (lastFocus && lastFocus.focus) lastFocus.focus({ preventScroll: true });
  }

  openBtn.addEventListener("click", open);
  menu.querySelectorAll("[data-menu-close]").forEach(function (el) { el.addEventListener("click", close); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") close(); });

  menu.querySelectorAll("[data-drawer-tab]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      close();
      openDrawer(btn.dataset.drawerTab);
    });
  });

  // Вход: большая кнопка внизу меню и «Заказы» / «КП» у гостя — окно входа по SMS
  function login() {
    close();
    var auth = document.getElementById("auth-open");
    if (auth) auth.click();
  }
  document.querySelectorAll("#menu-login, [data-menu-login], [data-header-login]").forEach(function (btn) { btn.addEventListener("click", login); });


  // Поиск: строка поверх шапки, Enter — в каталог с запросом (кнопка слева на телефоне, справа на компьютере)
  var form = document.getElementById("header-search");
  if (form) {
    var input = form.querySelector("input");
    ["search-open", "search-open-d"].forEach(function (id) {
      var btn = document.getElementById(id);
      if (btn) btn.addEventListener("click", function () { form.hidden = false; input.focus(); });
    });
    document.getElementById("search-close").addEventListener("click", function () { form.hidden = true; input.value = ""; });
    form.addEventListener("submit", function (e) { if (!input.value.trim()) { e.preventDefault(); input.focus(); } });
    input.addEventListener("keydown", function (e) { if (e.key === "Escape") { form.hidden = true; input.blur(); } });
  }
})();
