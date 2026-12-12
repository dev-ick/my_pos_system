from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Inventory, InventoryTransaction


class InventoryService:

    @staticmethod
    @transaction.atomic
    def add_stock(
        *,
        product,
        quantity,
        user=None,
        reference="",
        note="",
    ):
        quantity = Decimal(str(quantity))

        if quantity <= 0:
            raise ValidationError(
                "Stock quantity must be greater than zero."
            )

        inventory, _ = Inventory.objects.get_or_create(
            product=product,
            defaults={
                "quantity": Decimal("0.000"),
            },
        )

        inventory = (
            Inventory.objects
            .select_for_update()
            .get(pk=inventory.pk)
        )

        before = inventory.quantity
        after = before + quantity

        inventory.quantity = after
        inventory.save(
            update_fields=[
                "quantity",
                "updated_at",
            ]
        )

        InventoryTransaction.objects.create(
            inventory=inventory,
            transaction_type=(
                InventoryTransaction.TransactionType.STOCK_IN
            ),
            quantity=quantity,
            quantity_before=before,
            quantity_after=after,
            reference=reference,
            note=note,
            created_by=user,
        )

        return inventory

    @staticmethod
    @transaction.atomic
    def remove_stock(
        *,
        product,
        quantity,
        user=None,
        reference="",
        note="",
        transaction_type=InventoryTransaction.TransactionType.SALE,
    ):
        quantity = Decimal(str(quantity))

        if quantity <= 0:
            raise ValidationError(
                "Stock quantity must be greater than zero."
         )

        try:
            inventory = (
                Inventory.objects
                .select_for_update()
                .get(product=product)
            )
        except Inventory.DoesNotExist:
            raise ValidationError(
                f"No inventory record exists for {product.name}."
            )

        before = inventory.quantity

        if before < quantity:
            raise ValidationError(
                f"Insufficient stock for {product.name}. "
                f"Available: {before}, requested: {quantity}."
            )

        after = before - quantity

        inventory.quantity = after
        inventory.save(
            update_fields=[
                "quantity",
                "updated_at",
            ]
        )

        InventoryTransaction.objects.create(
            inventory=inventory,
            transaction_type=transaction_type,
            quantity=quantity,
            quantity_before=before,
            quantity_after=after,
            reference=reference,
            note=note,
            created_by=user,
        )

        return inventory