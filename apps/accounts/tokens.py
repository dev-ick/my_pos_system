from django.contrib.auth import get_user_model
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer

User = get_user_model()


class ActiveShopTokenRefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        try:
            refresh = self.token_class(attrs["refresh"])
        except TokenError as error:
            raise InvalidToken(str(error)) from error

        user_id = refresh.get("user_id")
        user = User.objects.filter(
            pk=user_id,
            is_active=True,
            shop__is_active=True,
        ).first()
        if user is None:
            raise AuthenticationFailed("This account is inactive.")
        if refresh.get("session_version", 0) != user.session_version:
            raise AuthenticationFailed("This account session has been revoked.")
        return super().validate(attrs)
