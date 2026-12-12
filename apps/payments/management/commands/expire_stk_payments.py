from django.core.management.base import BaseCommand

from apps.payments.services import expire_stk_payments


class Command(BaseCommand):
    help = "Mark STK requests failed when their callback timeout has elapsed."

    def handle(self, *args, **options):
        expired_count = expire_stk_payments()
        self.stdout.write(
            self.style.SUCCESS(f"Expired {expired_count} pending STK payment(s).")
        )
