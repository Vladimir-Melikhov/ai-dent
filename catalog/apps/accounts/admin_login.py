"""Вход в админку с лимитом попыток — те же счётчики, что у входа в панель (пароль у них общий)."""

from django.core.exceptions import ValidationError
from unfold.forms import AuthenticationForm

from apps.panel.access import login_blocked, login_failed, login_succeeded

from .phone import normalize_phone


class ThrottledLoginForm(AuthenticationForm):
    """5 неудачных попыток за 15 минут с одного IP или на один номер — дальше вход закрыт до конца окна."""

    def clean(self):
        raw = str(self.data.get("username", ""))
        phone = normalize_phone(raw) or raw[:32]
        if login_blocked(self.request, phone):
            raise ValidationError("Слишком много попыток. Подождите 15 минут.", code="throttled")
        try:
            cleaned = super().clean()
        except ValidationError:
            login_failed(self.request, phone)
            raise
        login_succeeded(self.request, phone)
        return cleaned
