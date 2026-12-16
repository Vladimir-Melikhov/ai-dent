import json

import psycopg2
import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import Client

from apps.accounts.models import AnonSession
from conftest import next_published
from .models import Conversation, Message
from .services import add_event

pytestmark = pytest.mark.django_db


def post_ticket(client, body=None):
    return client.post("/chat/ticket/", data=json.dumps(body or {}), content_type="application/json")


# --- тикет


def test_ticket_creates_guest_session_and_dialog(client, redis_client):
    response = post_ticket(client)
    assert response.status_code == 200
    data = response.json()

    conversation = Conversation.objects.get(pk=data["conversation_id"])
    session = AnonSession.objects.get()
    assert conversation.session == session and conversation.status == Conversation.Status.ACTIVE
    assert response.cookies["session_id"].value == str(session.pk)

    key = f"chat:ticket:{data['ticket']}"
    assert 0 < redis_client.ttl(key) <= settings.CHAT_TICKET_TTL
    assert json.loads(redis_client.get(key)) == {
        "conversation_id": conversation.pk, "user_id": None, "session_id": str(session.pk),
    }


def test_ticket_returns_current_dialog(client, redis_client):
    first = post_ticket(client).json()
    second = post_ticket(client).json()
    assert first["conversation_id"] == second["conversation_id"]
    assert first["ticket"] != second["ticket"]


def test_new_dialog_closes_current_and_notifies_tabs(client, redis_client, channel, django_capture_on_commit_callbacks):
    first = post_ticket(client).json()["conversation_id"]
    listener = channel(first)
    with django_capture_on_commit_callbacks(execute=True):
        second = post_ticket(client, {"new": True}).json()["conversation_id"]

    assert second != first
    assert Conversation.objects.get(pk=first).status == Conversation.Status.CLOSED
    assert Conversation.objects.get(pk=second).status == Conversation.Status.ACTIVE
    assert next_published(listener) == {"kind": "conversation_closed"}


def test_ticket_requires_csrf(redis_client):
    assert post_ticket(Client(enforce_csrf_checks=True)).status_code == 403


def test_ticket_only_post(client):
    assert client.get("/chat/ticket/").status_code == 405


# --- события


def test_event_is_stored_and_published_after_commit(client, redis_client, channel, django_capture_on_commit_callbacks):
    conversation = Conversation.objects.get(pk=post_ticket(client).json()["conversation_id"])
    listener = channel(conversation.pk)
    with django_capture_on_commit_callbacks(execute=True):
        message = add_event(conversation, Message.EventType.ORDER_CREATED, {"number": "AD-1", "total": 1000})

    assert message.role == Message.Role.EVENT
    assert next_published(listener) == {
        "kind": "event", "message_id": message.pk, "event_type": "order_created",
        "payload": {"number": "AD-1", "total": 1000},
    }


# --- виджет


def test_widget_hidden_until_enabled(client, settings):
    settings.CHAT_WIDGET_ENABLED = False
    assert 'id="chat-widget"' not in client.get("/catalog/").content.decode()
    settings.CHAT_WIDGET_ENABLED = True
    assert 'id="chat-widget"' in client.get("/catalog/").content.decode()


# --- админка диалогов


def test_admin_shows_dialog_read_only(admin_client):
    conversation = Conversation.objects.create(session=AnonSession.objects.create())
    Message.objects.create(conversation=conversation, role=Message.Role.USER, content="Нужен микроскоп, мой тел. 89990001122")
    Message.objects.create(conversation=conversation, role=Message.Role.TOOL, content="служебный результат")

    listing = admin_client.get("/admin/chat/conversation/")
    page = admin_client.get(f"/admin/chat/conversation/{conversation.pk}/change/").content.decode()

    assert listing.status_code == 200
    # Исходный текст клиента виден менеджеру; служебное и кнопки сохранения — нет
    assert "Нужен микроскоп, мой тел. 89990001122" in page
    assert "служебный результат" not in page
    assert 'name="_save"' not in page


# --- роль БД для api


@pytest.mark.django_db(transaction=True)
def test_api_role_has_no_access_to_personal_data():
    call_command("grant_api_role")
    db = connection.settings_dict
    conn = psycopg2.connect(
        dbname=db["NAME"], user=settings.API_DB_USER, password=settings.API_DB_PASSWORD,
        host=db["HOST"], port=db["PORT"],
    )
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            for table in ["accounts_user", "accounts_anonsession", "orders_order", "orders_invoice",
                          "leads_lead", "django_session", "panel_entry", "panel_deal", "panel_server"]:
                with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                    cur.execute(f"SELECT 1 FROM {table} LIMIT 1")
            # Статус и владельца диалога меняет только Django
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute("UPDATE chat_conversation SET status = 'closed'")

            cur.execute("SELECT count(*) FROM catalog_product")
            cur.execute("SELECT count(*) FROM orders_cartitem")
            cur.execute("UPDATE chat_conversation SET last_message_at = now()")
            cur.execute("SELECT count(*) FROM chat_message")
    finally:
        conn.close()


# --- база знаний


def test_import_kb_creates_active_version_once(tmp_path, capsys):
    from .models import KnowledgeBaseVersion

    path = tmp_path / "kb.md"
    path.write_text("# База\nЛупа Zumax SLF — 48 500 ₽", encoding="utf-8")
    call_command("import_kb", str(path), "--if-empty")
    output = capsys.readouterr().out
    version = KnowledgeBaseVersion.objects.get()
    assert version.is_active and version.source == "import" and version.char_count == len(path.read_text().strip())
    assert "48 500 ₽" in output  # предупреждение о ценах, импорт не блокируется

    call_command("import_kb", str(path), "--if-empty")
    assert KnowledgeBaseVersion.objects.count() == 1


def test_real_knowledge_base_file_imports():
    from pathlib import Path

    from .models import KnowledgeBaseVersion

    call_command("import_kb", str(Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md"))
    content = KnowledgeBaseVersion.objects.get(is_active=True).content
    assert "зачёркн" not in content and "ЗАГЛУШКА" not in content


def test_kb_v2_migration_replaces_active_version_with_file():
    """0008 на базе 2.0 ничего не делает; 0009 ставит файл целиком новой версией, прежняя остаётся; второй прогон — ничего."""
    import importlib
    from pathlib import Path

    from django.apps import apps as django_apps

    from .models import KnowledgeBaseVersion

    scanners = importlib.import_module("apps.chat.migrations.0008_kb_scanners")
    v2 = importlib.import_module("apps.chat.migrations.0009_kb_v2")
    current = (Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md").read_text(encoding="utf-8").strip()
    old = KnowledgeBaseVersion.objects.create(content="Старая база из админки", source="admin", is_active=True, char_count=22)

    scanners.add_scanners(django_apps, None)
    assert KnowledgeBaseVersion.objects.count() == 1

    v2.load_v2(django_apps, None)
    active = KnowledgeBaseVersion.objects.get(is_active=True)
    old.refresh_from_db()
    assert active.content == current and active.char_count == len(current) and active.source == "import"
    assert not old.is_active and old.content == "Старая база из админки"
    for heading in ("## 4. Передача менеджеру", "## 10. Каталог луп", "## 25. Интраоральные сканеры", v2.MARKER):
        assert heading in active.content
    assert "Labomed" not in active.content and "Мнение консультанта" not in active.content

    v2.load_v2(django_apps, None)
    assert KnowledgeBaseVersion.objects.count() == 2


def kb_without(path, *names):
    """Текст файла базы без правок перечисленных миграций (от новой к старой): какой база была до них."""
    import importlib

    text = path.read_text(encoding="utf-8").strip()
    for name in names:
        for old, new in importlib.import_module(f"apps.chat.migrations.{name}").PAIRS:
            assert text.count(new) == 1  # файл и миграция говорят одно и то же
            text = text.replace(new, old)
    return text


def test_kb_essential_mora_migration_patches_active_version():
    """0010 вставляет правило «Essential + Мора дешевле Premium» в активную базу 2.0 — получается ровно текст файла
    без правок 0011, правки из админки в других местах остаются; второй прогон и база без нужных мест — ничего не меняют."""
    import importlib
    from pathlib import Path

    from django.apps import apps as django_apps

    from .models import KnowledgeBaseVersion

    mora = importlib.import_module("apps.chat.migrations.0010_kb_essential_mora")
    # база, какой она была после 0010: правки следующей миграции (0011) откатываются
    current = kb_without(Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md", "0011_kb_zeiss_modes")
    before = current
    for old, new in mora.PAIRS:
        assert current.count(new) == 1  # файл и миграция говорят одно и то же
        before = before.replace(new, old)
    edited = before + "\n\nПравка из админки"
    prev = KnowledgeBaseVersion.objects.create(content=edited, source="import", is_active=True, char_count=len(edited))

    mora.add_rule(django_apps, None)
    active = KnowledgeBaseVersion.objects.get(is_active=True)
    prev.refresh_from_db()
    assert active.content == current + "\n\nПравка из админки" and active.char_count == len(active.content)
    assert not prev.is_active and prev.content == edited
    assert "всегда дешевле Premium" in active.content

    mora.add_rule(django_apps, None)
    assert KnowledgeBaseVersion.objects.count() == 2

    KnowledgeBaseVersion.objects.update(is_active=False)
    KnowledgeBaseVersion.objects.create(content="Переписанная база", source="admin", is_active=True, char_count=17)
    mora.add_rule(django_apps, None)
    assert KnowledgeBaseVersion.objects.count() == 3
    assert KnowledgeBaseVersion.objects.get(is_active=True).content == "Переписанная база"


def test_kb_zeiss_modes_migration_patches_active_version():
    """0011: у Essential режимов TrueLight, NoGlare, Fluorescence нет, у Classic Plus и Premium — за доплату; «набора для
    режимов» больше нет. В активную базу вносятся только эти места — получается ровно текст файла, правка из админки
    остаётся; второй прогон и переписанная база — без изменений."""
    import importlib
    from pathlib import Path

    from django.apps import apps as django_apps

    from .models import KnowledgeBaseVersion

    modes = importlib.import_module("apps.chat.migrations.0011_kb_zeiss_modes")
    path = Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md"
    current = path.read_text(encoding="utf-8").strip()
    edited = kb_without(path, "0011_kb_zeiss_modes") + "\n\nПравка из админки"
    assert "набор для режимов визуализации" in edited.lower()
    prev = KnowledgeBaseVersion.objects.create(content=edited, source="import", is_active=True, char_count=len(edited))

    modes.fix_modes(django_apps, None)
    active = KnowledgeBaseVersion.objects.get(is_active=True)
    prev.refresh_from_db()
    assert active.content == current + "\n\nПравка из админки" and active.char_count == len(active.content)
    assert not prev.is_active and prev.content == edited
    assert "набор для режимов" not in active.content.lower() and "Набор и модули" not in active.content
    assert "У Essential режимов нет и добавить их нельзя" in active.content

    modes.fix_modes(django_apps, None)
    assert KnowledgeBaseVersion.objects.count() == 2

    KnowledgeBaseVersion.objects.update(is_active=False)
    KnowledgeBaseVersion.objects.create(content="Переписанная база", source="admin", is_active=True, char_count=17)
    modes.fix_modes(django_apps, None)
    assert KnowledgeBaseVersion.objects.count() == 3


def test_kb_zeiss_comparison_migration_adds_rule():
    """0012: правило «как сравнивать Zeiss» вставляется в активную базу — получается ровно текст файла, правка из
    админки остаётся; второй прогон ничего не меняет."""
    import importlib
    from pathlib import Path

    from django.apps import apps as django_apps

    from .models import KnowledgeBaseVersion

    rule = importlib.import_module("apps.chat.migrations.0012_kb_zeiss_comparison")
    path = Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md"
    edited = kb_without(path, "0012_kb_zeiss_comparison") + "\n\nПравка из админки"
    assert "Сравнение Zeiss" not in edited
    KnowledgeBaseVersion.objects.create(content=edited, source="import", is_active=True, char_count=len(edited))

    rule.add_rule(django_apps, None)
    active = KnowledgeBaseVersion.objects.get(is_active=True)
    assert active.content == path.read_text(encoding="utf-8").strip() + "\n\nПравка из админки"
    assert "без Premium" in active.content
    rule.add_rule(django_apps, None)
    assert KnowledgeBaseVersion.objects.count() == 2


def test_kb_alltion_zumax_soft_migration_adds_amendment():
    """0013: поправка «акцент на Alltion мягкий» добавляется к правилу 6, само правило не меняется."""
    import importlib
    from pathlib import Path

    from django.apps import apps as django_apps

    from .models import KnowledgeBaseVersion

    rule = importlib.import_module("apps.chat.migrations.0013_kb_alltion_zumax_soft")
    path = Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md"
    later = "0016_kb_beam_splitter_on_request"  # убрала делитель луча из той же поправки
    edited = kb_without(path, later, "0013_kb_alltion_zumax_soft") + "\n\nПравка из админки"
    assert "акцент мягкий" not in edited and "Zumax при этом не принижать." in edited
    KnowledgeBaseVersion.objects.create(content=edited, source="import", is_active=True, char_count=len(edited))

    rule.add_rule(django_apps, None)
    active = KnowledgeBaseVersion.objects.get(is_active=True)
    assert active.content == kb_without(path, later) + "\n\nПравка из админки"
    rule.add_rule(django_apps, None)
    assert KnowledgeBaseVersion.objects.count() == 2


def test_kb_mora_fora_viewpivot_migration_adds_amendments():
    """0014: «Мора, FORA и ViewPivot — одно и то же» добавляется к глоссарию и к ответу про отличия, старый текст на месте."""
    import importlib
    from pathlib import Path

    from django.apps import apps as django_apps

    from .models import KnowledgeBaseVersion

    rule = importlib.import_module("apps.chat.migrations.0014_kb_mora_fora_viewpivot")
    path = Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md"
    edited = kb_without(path, "0014_kb_mora_fora_viewpivot") + "\n\nПравка из админки"
    assert "Мора, FORA и ViewPivot — по сути одно и то же" not in edited
    KnowledgeBaseVersion.objects.create(content=edited, source="import", is_active=True, char_count=len(edited))

    rule.add_rule(django_apps, None)
    active = KnowledgeBaseVersion.objects.get(is_active=True)
    assert active.content == path.read_text(encoding="utf-8").strip() + "\n\nПравка из админки"
    rule.add_rule(django_apps, None)
    assert KnowledgeBaseVersion.objects.count() == 2


def test_kb_beam_splitter_migration_adds_amendments():
    """0015: делитель луча для внешней камеры, телефона и ассистентского тубуса — к глоссарию и вопросам, старый текст на месте."""
    import importlib
    from pathlib import Path

    from django.apps import apps as django_apps

    from .models import KnowledgeBaseVersion

    rule = importlib.import_module("apps.chat.migrations.0015_kb_beam_splitter")
    path = Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md"
    edited = kb_without(path, "0015_kb_beam_splitter") + "\n\nПравка из админки"
    assert "Можно ли снимать на телефон" not in edited
    KnowledgeBaseVersion.objects.create(content=edited, source="import", is_active=True, char_count=len(edited))

    rule.add_rule(django_apps, None)
    active = KnowledgeBaseVersion.objects.get(is_active=True)
    assert active.content == path.read_text(encoding="utf-8").strip() + "\n\nПравка из админки"
    rule.add_rule(django_apps, None)
    assert KnowledgeBaseVersion.objects.count() == 2


def test_kb_beam_splitter_on_request_migration():
    """0016: про делитель луча — к месту, а не лишний раз; из сильных сторон Zumax он убран, остальное на месте."""
    import importlib
    from pathlib import Path

    from django.apps import apps as django_apps

    from .models import KnowledgeBaseVersion

    rule = importlib.import_module("apps.chat.migrations.0016_kb_beam_splitter_on_request")
    path = Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md"
    edited = kb_without(path, "0016_kb_beam_splitter_on_request") + "\n\nПравка из админки"
    assert "лишний раз про делитель луча не упоминать" not in edited and "пятна, делитель луча, стул" in edited
    KnowledgeBaseVersion.objects.create(content=edited, source="import", is_active=True, char_count=len(edited))

    rule.add_rule(django_apps, None)
    active = KnowledgeBaseVersion.objects.get(is_active=True)
    assert active.content == path.read_text(encoding="utf-8").strip() + "\n\nПравка из админки"
    rule.add_rule(django_apps, None)
    assert KnowledgeBaseVersion.objects.count() == 2


def test_kb_mount_in_documents_migration():
    """0017: крепление микроскопа в КП, заказе и счёте — поправка к пункту 6 раздела 8.3, старый текст на месте."""
    import importlib
    from pathlib import Path

    from django.apps import apps as django_apps

    from .models import KnowledgeBaseVersion

    rule = importlib.import_module("apps.chat.migrations.0017_kb_mount_in_documents")
    path = Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md"
    edited = kb_without(path, "0017_kb_mount_in_documents") + "\n\nПравка из админки"
    assert "В КП попадает только базовая модель" in edited and "одно КП, две строки" not in edited
    KnowledgeBaseVersion.objects.create(content=edited, source="import", is_active=True, char_count=len(edited))

    rule.add_rule(django_apps, None)
    active = KnowledgeBaseVersion.objects.get(is_active=True)
    assert active.content == path.read_text(encoding="utf-8").strip() + "\n\nПравка из админки"
    rule.add_rule(django_apps, None)
    assert KnowledgeBaseVersion.objects.count() == 2


def test_admin_save_creates_new_active_version(admin_client):
    from .models import KnowledgeBaseVersion

    admin_client.post("/admin/chat/knowledgebaseversion/add/", {"content": "Версия 1", "comment": "первая"})
    first = KnowledgeBaseVersion.objects.get()
    response = admin_client.post(f"/admin/chat/knowledgebaseversion/{first.pk}/change/",
                                 {"content": "Версия 2 — цена 1 000 ₽", "comment": "вторая"}, follow=True)

    first.refresh_from_db()
    second = KnowledgeBaseVersion.objects.exclude(pk=first.pk).get()
    assert first.content == "Версия 1" and not first.is_active  # прежняя версия не меняется
    assert second.is_active and second.content == "Версия 2 — цена 1 000 ₽"
    page = response.content.decode()
    assert "Сохранено как версия" in page and "суммы в рублях" in page


def test_admin_upload_and_rollback(admin_client):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from .models import KnowledgeBaseVersion

    admin_client.post("/admin/chat/knowledgebaseversion/add/", {"content": "Старая"})
    old = KnowledgeBaseVersion.objects.get()
    upload = SimpleUploadedFile("kb.md", "Из файла".encode(), content_type="text/markdown")
    admin_client.post("/admin/chat/knowledgebaseversion/add/", {"content": "", "upload": upload})
    new = KnowledgeBaseVersion.objects.get(is_active=True)
    assert new.content == "Из файла" and new.source == "upload"

    admin_client.post("/admin/chat/knowledgebaseversion/",
                      {"action": "make_active", "_selected_action": [old.pk]})
    assert KnowledgeBaseVersion.objects.get(is_active=True) == old


def test_admin_rejects_empty_and_wrong_file(admin_client):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from .models import KnowledgeBaseVersion

    admin_client.post("/admin/chat/knowledgebaseversion/add/", {"content": "  "})
    upload = SimpleUploadedFile("kb.pdf", b"%PDF", content_type="application/pdf")
    admin_client.post("/admin/chat/knowledgebaseversion/add/", {"content": "", "upload": upload})
    assert not KnowledgeBaseVersion.objects.exists()


# --- главная: чат на первом экране


def test_landing_has_inline_chat_without_floating_button(client, settings, redis_client):
    settings.CHAT_WIDGET_ENABLED = True
    page = client.get("/").content.decode()
    assert 'data-mode="inline"' in page and 'id="chat-input"' in page
    assert 'id="chat-open"' not in page and 'id="chat-panel"' not in page
    assert 'id="agent-down" hidden' in page
    # Новый посетитель: чат подключится с первым вопросом, гостевая сессия не создаётся
    assert 'data-has-dialog="0"' in page and not AnonSession.objects.exists()

    # На остальных страницах — плавающая кнопка и панель
    other = client.get("/catalog/").content.decode()
    assert 'id="chat-open"' in other and 'data-mode="inline"' not in other


def test_landing_shows_started_dialog(client, settings, redis_client):
    settings.CHAT_WIDGET_ENABLED = True
    conversation = Conversation.objects.get(pk=post_ticket(client).json()["conversation_id"])
    assert 'data-has-dialog="0"' in client.get("/").content.decode()  # диалог пустой
    Message.objects.create(conversation=conversation, role=Message.Role.USER, content="Нужен микроскоп")
    assert 'data-has-dialog="1"' in client.get("/").content.decode()


def test_landing_falls_back_to_catalog_search_when_agent_unavailable(client, settings, redis_client):
    settings.CHAT_WIDGET_ENABLED = True
    redis_client.set("chat:agent_unavailable", "model", ex=60)
    page = client.get("/").content.decode()
    assert 'id="hero-search"' in page and 'id="chat-widget"' not in page and 'id="chat-open"' not in page
    assert 'id="agent-down" >' in page or 'id="agent-down"  >' in page
    assert "Агент временно не работает" in page and "Поиск по каталогу" in page


def test_landing_without_widget_is_plain_search(client, settings, redis_client):
    settings.CHAT_WIDGET_ENABLED = False
    page = client.get("/").content.decode()
    assert 'id="hero-search"' in page and 'id="chat-widget"' not in page and 'id="agent-down"' not in page


# --- КП


@pytest.fixture
def quote(client, redis_client):
    import datetime
    from decimal import Decimal

    from .models import Quote

    client.post("/chat/ticket/", data="{}", content_type="application/json")
    session = AnonSession.objects.get()
    return Quote.objects.create(
        number="KP-20261007-ABC123", session=session, total=Decimal("1078500"),
        valid_until=datetime.date(2026, 10, 21),
        items=[
            {"product_id": 1, "name": "Микроскоп EXTARO", "quantity": 1, "unit_price_rub": "1000000.00",
             "line_total_rub": "1000000.00", "source_price": "1000000.00", "source_currency": "RUB",
             "exchange_rate": None},
            {"product_id": 2, "name": "Лупа Lercher", "quantity": 1, "unit_price_rub": "78500.00",
             "line_total_rub": "78500.00", "source_price": "750.00", "source_currency": "EUR",
             "exchange_rate": "104.666667"},
        ],
    )


def test_quote_pdf_for_owner_only(client, quote, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    response = client.get(f"/chat/quote/{quote.pk}/")
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert b"".join(response.streaming_content).startswith(b"%PDF")
    quote.refresh_from_db()
    assert quote.pdf_path == f"quotes/kp-{quote.pk}.pdf" and (tmp_path / quote.pdf_path).exists()

    assert Client().get(f"/chat/quote/{quote.pk}/").status_code == 404


def test_quotes_history_in_profile(client):
    import datetime
    from decimal import Decimal

    from apps.accounts.models import User

    from .models import Quote

    assert client.get("/chat/quotes/").json() == {"items": []}
    user = User.objects.create_user("+79001234567", "pass-12345")
    other = User.objects.create_user("+79001234568", "pass-12345")
    today = datetime.date.today()
    mine = Quote.objects.create(number="KP-1", user=user, total=Decimal("1000"), valid_until=today + datetime.timedelta(days=5),
                                items=[{"name": "Лупа", "quantity": 1}])
    Quote.objects.create(number="KP-2", user=user, total=Decimal("2000"), valid_until=today - datetime.timedelta(days=1))
    Quote.objects.create(number="KP-3", user=other, total=Decimal("3000"), valid_until=today)
    client.force_login(user)
    items = client.get("/chat/quotes/").json()["items"]
    assert sorted(i["number"] for i in items) == ["KP-1", "KP-2"]
    by_number = {i["number"]: i for i in items}
    assert by_number["KP-2"]["status"] == "Срок истёк" and by_number["KP-1"]["status"].startswith("Действует до")
    assert by_number["KP-1"]["url"] == f"/chat/quote/{mine.pk}/"


def test_quote_document_has_no_requisites_or_client_data(quote):
    from apps.orders.pdf import SELLER
    from .quote_pdf import CURRENCY_NOTE, quote_document

    doc = quote_document(quote)
    text = json.dumps(doc, ensure_ascii=False)
    assert SELLER["inn"] not in text and SELLER["account"] not in text and "ИНН" not in text
    assert "1 000 000 ₽" in text and "78 500 ₽" in text and doc["total"] == "1 078 500 ₽"
    assert CURRENCY_NOTE in doc["notes"] and "не является счётом" in text


def test_quote_admin(admin_client, quote):
    assert admin_client.get("/admin/chat/quote/").status_code == 200


# --- расход модели по дням


def test_usage_summary_by_day(admin_client):
    from decimal import Decimal

    from django.utils import timezone
    from .models import LLMUsage

    conversation = Conversation.objects.create(session=AnonSession.objects.create())
    common = {"configured_model": "claude-opus-5-5", "model": "claude-opus-5-5"}
    LLMUsage.objects.create(conversation=conversation, request_id="r1", input_tokens=1000, cache_read_tokens=3000,
                            output_tokens=500, cost_usd=Decimal("0.02"), **common)
    LLMUsage.objects.create(conversation=conversation, request_id="r2", input_tokens=1000, cache_read_tokens=3000,
                            output_tokens=500, cost_usd=Decimal("0.03"), attempt_type="fallback_message", **common)
    LLMUsage.objects.create(conversation=None, request_id="r3", input_tokens=10, output_tokens=5,
                            cost_usd=Decimal("1.00"), created_at=timezone.now() - timezone.timedelta(days=2), **common)

    page = admin_client.get("/admin/chat/llmusage/").content.decode()
    today = timezone.localtime(timezone.now(), timezone.get_fixed_timezone(180)).strftime("%d.%m.%Y")
    assert "Сводка по дням" in page and today in page
    assert "<strong>0,05</strong>" in page and "<strong>1,00</strong>" in page  # и попытка без диалога
    assert "75 %" in page and "50 %" in page  # доля чтения из кэша, доля резервной модели


# --- заголовок главной: печатающиеся фразы

def test_landing_title_shows_first_phrase_and_passes_all_to_script(client, settings, redis_client):
    settings.HERO_PHRASES = ["Первая/строка", "Вторая", "Третья <b>"]
    html = client.get("/").content.decode()
    assert 'id="hero-title"' in html and "Первая<br>строка" in html  # без JS видна первая фраза
    import json
    import re

    raw = re.search(r'<script id="hero-phrases" type="application/json">(.*?)</script>', html, re.S).group(1)
    assert json.loads(raw) == ["Первая/строка", "Вторая", "Третья <b>"]
    assert "<b>" not in raw  # разметка из .env не попадает на страницу как есть
    assert "js/hero-typing" in html


def test_default_hero_phrases():
    from django.conf import settings

    assert len(settings.HERO_PHRASES) >= 3 and all(settings.HERO_PHRASES)
