from rest_framework.permissions import BasePermission

from apps.accounts.models import User


OWNER_MANAGER_ROLES = {User.Role.OWNER, User.Role.MANAGER}
SHOP_ROLES = {role for role, _ in User.Role.choices}


class ShopRolePermission(BasePermission):
    message = "Your account role is not allowed to perform this action."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        shop = user.shop
        if shop is None or not shop.is_active:
            return False

        method = "GET" if request.method == "HEAD" else request.method
        if method == "OPTIONS":
            return True
        allowed_roles = getattr(view, "role_permissions", {}).get(method)
        if allowed_roles is None:
            return False
        return user.role in allowed_roles
