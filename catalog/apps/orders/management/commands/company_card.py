from pathlib import Path

from django.core.management.base import BaseCommand

from apps.orders.company_card import generate_company_card_pdf


class Command(BaseCommand):
    help = "PDF «Карточка компании» с реквизитами из счёта. По умолчанию — Карточка-компании.pdf в текущей папке"

    def add_arguments(self, parser):
        parser.add_argument("path", nargs="?", default="Карточка-компании.pdf")

    def handle(self, *args, path, **options):
        Path(path).write_bytes(generate_company_card_pdf())
        self.stdout.write(f"Готово: {Path(path).resolve()}")
