// Колесо брендов на главной: лента названий крутится сама; свайп пальцем, мышь или жест трекпада вбок
// крутят быстрее, медленнее или назад — с инерцией, потом колесо плавно возвращается к своей скорости.
// По краям названия гаснут и разворачиваются, в центре — ярко. Работает, только пока колесо видно на экране
(function () {
  var view = document.querySelector("[data-brand-wheel]");
  if (!view) return;
  var list = view.querySelector(".brand-wheel__list");
  var still = window.matchMedia("(prefers-reduced-motion: reduce)");

  // ещё круги тех же брендов — чтобы лента шла без шва в обе стороны и на широком экране
  var once = list.innerHTML.replace(/<a /g, '<a tabindex="-1" aria-hidden="true" ');
  list.insertAdjacentHTML("beforeend", once + once);
  var items = Array.prototype.slice.call(list.querySelectorAll(".brand-wheel__item"));

  var AUTO = 34;               // своя скорость, пикселей в секунду
  var offset = 0, speed = AUTO, last = 0, running = false, visible = false, hover = false;
  var drag = null, moved = false;

  function loop() { return list.scrollWidth / 3; }

  function paint() {
    var width = loop();
    if (width) offset = ((offset % width) + width) % width;
    list.style.transform = "translateX(" + (-offset) + "px)";
    var box = view.getBoundingClientRect(), mid = box.left + box.width / 2, radius = box.width / 2;
    items.forEach(function (el) {
      var r = el.getBoundingClientRect();
      var d = Math.max(-1, Math.min(1, (r.left + r.width / 2 - mid) / radius));
      var a = Math.abs(d);
      el.style.opacity = String(Math.max(.08, 1 - Math.pow(a, 1.5)));
      el.style.transform = "perspective(700px) rotateY(" + (d * 38) + "deg) scale(" + (1 - a * .18) + ")";
    });
  }

  function frame(t) {
    if (!running) return;
    var dt = last ? Math.min(64, t - last) / 1000 : 0;
    last = t;
    if (!drag) {
      var target = hover ? 0 : (still.matches ? 0 : AUTO);
      speed += (target - speed) * Math.min(1, dt * 1.6);   // инерция после свайпа гаснет к своей скорости
      offset += speed * dt;
    }
    paint();
    requestAnimationFrame(frame);
  }

  function update() {
    if (visible && !running) { running = true; last = 0; requestAnimationFrame(frame); }
    if (!visible) running = false;
  }

  // свайп и перетаскивание мышью
  view.addEventListener("pointerdown", function (e) {
    if (e.button !== 0) return;
    drag = { x: e.clientX, t: e.timeStamp, id: e.pointerId };
    moved = false;
    speed = 0;
  });
  view.addEventListener("pointermove", function (e) {
    if (!drag || e.pointerId !== drag.id) return;
    var dx = e.clientX - drag.x, dt = Math.max(1, e.timeStamp - drag.t);
    if (!moved && Math.abs(dx) > 4) {
      moved = true;
      view.classList.add("is-dragging");
      try { view.setPointerCapture(e.pointerId); } catch (err) { /* не страшно */ }
    }
    if (!moved) return;
    offset -= dx;
    speed = speed * .6 + (-dx / dt * 1000) * .4;       // скорость пальца — для инерции
    drag.x = e.clientX; drag.t = e.timeStamp;
    if (!running) paint();
  });
  function release(e) {
    if (!drag || (e && e.pointerId !== drag.id)) return;
    drag = null;
    view.classList.remove("is-dragging");
    speed = Math.max(-3000, Math.min(3000, speed));
  }
  view.addEventListener("pointerup", release);
  view.addEventListener("pointercancel", release);
  // после перетаскивания отпускание мыши на названии — не переход по ссылке
  view.addEventListener("click", function (e) { if (moved) { e.preventDefault(); moved = false; } }, true);

  // жест трекпада вбок (на Маке двумя пальцами); вертикальная прокрутка страницы не трогается
  view.addEventListener("wheel", function (e) {
    if (Math.abs(e.deltaX) <= Math.abs(e.deltaY)) return;
    e.preventDefault();
    offset += e.deltaX;
    speed = Math.max(-3000, Math.min(3000, e.deltaX * 30));
  }, { passive: false });

  // мышь над колесом — оно замирает, чтобы попасть по бренду (на телефоне касание паузу не включает)
  view.addEventListener("pointerenter", function (e) { if (e.pointerType === "mouse") hover = true; });
  view.addEventListener("pointerleave", function (e) { if (e.pointerType === "mouse") hover = false; });
  new IntersectionObserver(function (entries) { visible = entries[0].isIntersecting; update(); }).observe(view);
  paint();
})();
