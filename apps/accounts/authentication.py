from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication


class ActiveShopJWTAuthentication(JWTAuthentication):
    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if user.shop_id is None or not user.shop.is_active:
            raise AuthenticationFailed("This account's shop is inactive.")
        if validated_token.get("session_version", 0) != user.session_version:
            raise AuthenticationFailed("This account session has been revoked.")
        return user
