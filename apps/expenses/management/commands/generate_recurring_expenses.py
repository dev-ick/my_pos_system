from django.core.management.base import BaseCommand

from apps.expenses.services import generate_due_expenses


class Command(BaseCommand):
    help = "Generate expense records for due recurring expense schedules."

    def handle(self, *args, **options):
        generated = generate_due_expenses()
        self.stdout.write(
            self.style.SUCCESS(f"Generated {generated} recurring expense(s).")
        )
