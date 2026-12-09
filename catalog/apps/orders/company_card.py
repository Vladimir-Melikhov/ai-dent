"""PDF «Карточка компании»: реквизиты ИП для партнёров и поставщиков. Данные — SELLER (те же, что в счёте)."""

import io
import os

from django.conf import settings
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from .pdf import BG, FAINT, FONT_DIR, INK, LEFT, MUTED, PAGE_H, PAGE_W, RIGHT, SELLER, TEETH, _fonts, glass, spaced, wrap_text

LOGO = os.path.normpath(os.path.join(os.path.dirname(FONT_DIR), "..", "img", "logo.webp"))
SITE = "aident24.ru"

ROW_H = 8.6 * mm
LABEL_W = 52 * mm
CAPTION_H = 13 * mm


def sections() -> list[tuple[str, list[tuple[str, str]], bool]]:
    """(заголовок, строки «подпись — значение», тёмная карточка)."""
    contacts = [("Сайт", SITE)]
    if settings.CONTACT_PHONE:
        contacts.append(("Телефон", settings.CONTACT_PHONE))
    if settings.CONTACT_EMAIL:
        contacts.append(("Почта", settings.CONTACT_EMAIL))
    if settings.CONTACT_TELEGRAM:
        contacts.append(("Телеграм", "@" + settings.CONTACT_TELEGRAM))
    if settings.CONTACT_INSTAGRAM:
        contacts.append(("Инстаграм", "@" + settings.CONTACT_INSTAGRAM))
    return [
        ("Общие сведения", [
            ("Полное наименование", SELLER["name"]),
            ("Сокращённое наименование", SELLER["short_name"]),
            ("ИНН", SELLER["inn"]),
            ("ОГРНИП", SELLER["ogrnip"]),
        ], False),
        ("Банковские реквизиты", [
            ("Расчётный счёт", SELLER["account"]),
            ("Банк", SELLER["bank"]),
            ("БИК", SELLER["bik"]),
            ("Корр. счёт", SELLER["corr_account"]),
        ], True),
        ("Контакты", contacts, False),
    ]


def _hero(c, fonts):
    """Фон, большой стеклянный зуб справа, логотип и заголовок."""
    reg, bold = fonts
    c.setFillColor(BG)
    c.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)

    if os.path.exists(TEETH):
        c.saveState()
        size = 76 * mm
        c.translate(PAGE_W - 44 * mm, PAGE_H - 44 * mm)
        c.rotate(-10)
        c.drawImage(TEETH, -size / 2, -size / 2, width=size, height=size * 1024 / 1051, mask="auto")
        c.restoreState()
        # Тот же зуб еле заметно внизу — как на счёте
        c.saveState()
        c.setFillAlpha(0.07)
        size = 150 * mm
        c.translate(30 * mm, 40 * mm)
        c.rotate(14)
        c.drawImage(TEETH, -size / 2, -size / 2, width=size, height=size * 1024 / 1051, mask="auto")
        c.restoreState()

    top = PAGE_H - 22 * mm
    if os.path.exists(LOGO):
        logo_w = 48 * mm
        c.drawImage(LOGO, LEFT, top - logo_w * 160 / 633, width=logo_w, height=logo_w * 160 / 633, mask="auto")
    else:
        c.setFont(bold, 22)
        c.setFillColor(INK)
        c.drawString(LEFT, top - 10 * mm, SELLER["brand"])
    spaced(c, LEFT, top - 19 * mm, SELLER["tagline"], reg, 7.5, MUTED)

    c.setFillColor(INK)
    c.setFont(bold, 30)
    c.drawString(LEFT, PAGE_H - 70 * mm, "Карточка компании")
    c.setFont(reg, 10)
    c.setFillColor(MUTED)
    c.drawString(LEFT, PAGE_H - 77.5 * mm, f"{SELLER['short_name']} · ИНН {SELLER['inn']}")

    c.setStrokeColor(INK)
    c.setLineWidth(0.8)
    c.line(LEFT, PAGE_H - 87 * mm, RIGHT, PAGE_H - 87 * mm)


def _section(c, fonts, y, caption, rows, dark) -> float:
    """Карточка с подписью и строками; возвращает y под ней."""
    reg, bold = fonts
    value_x = LEFT + 7 * mm + LABEL_W
    value_w = RIGHT - 7 * mm - value_x
    laid = [(label, wrap_text(c, value, bold, 10.5, value_w)) for label, value in rows]
    height = CAPTION_H + sum(len(lines) - 1 for _, lines in laid) * 5 * mm + len(laid) * ROW_H + 2 * mm
    glass(c, LEFT, y - height, RIGHT - LEFT, height, dark=dark)

    spaced(c, LEFT + 7 * mm, y - 8.5 * mm, caption, bold, 7.5, colors.white if dark else INK)
    ty = y - CAPTION_H - 4.5 * mm
    for i, (label, lines) in enumerate(laid):
        if i:
            c.saveState()
            c.setStrokeColor(colors.white if dark else INK)
            c.setStrokeAlpha(0.14 if dark else 0.08)
            c.setLineWidth(0.5)
            c.line(LEFT + 7 * mm, ty + ROW_H - 2.6 * mm, RIGHT - 7 * mm, ty + ROW_H - 2.6 * mm)
            c.restoreState()
        c.setFont(reg, 8.5)
        c.setFillColor(FAINT if dark else MUTED)
        c.drawString(LEFT + 7 * mm, ty, label)
        c.setFont(bold, 10.5)
        c.setFillColor(colors.white if dark else INK)
        for line in lines:
            c.drawString(value_x, ty, line)
            ty -= 5 * mm
        ty -= ROW_H - 5 * mm
    return y - height


def generate_company_card_pdf() -> bytes:
    fonts = _fonts()
    reg, _ = fonts
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(f"Карточка компании — {SELLER['short_name']}")
    c.setAuthor(SELLER["brand"])

    _hero(c, fonts)
    y = PAGE_H - 95 * mm
    for caption, rows, dark in sections():
        y = _section(c, fonts, y, caption, rows, dark) - 6 * mm

    c.setStrokeColor(colors.HexColor("#d6d4d2"))
    c.setLineWidth(0.6)
    c.line(LEFT, 20 * mm, RIGHT, 20 * mm)
    c.setFont(reg, 7.5)
    c.setFillColor(FAINT)
    c.drawRightString(RIGHT, 14.5 * mm, f"{SELLER['brand']} · {SITE}")

    c.showPage()
    c.save()
    return buf.getvalue()
