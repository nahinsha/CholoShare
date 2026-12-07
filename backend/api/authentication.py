from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken

from accounts.models import UserAccount
from api.tokens import session_is_blacklisted


class VersionedJWTAuthentication(JWTAuthentication):
    """Normal access JWT authentication with the project's token-version guard."""

    def get_validated_token(self, raw_token):
        token = super().get_validated_token(raw_token)
        if token.get('token_type') != 'access':
            raise InvalidToken('An access token is required.')
        return token

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        version = validated_token.get('token_version')
        if version is None or version != user.token_version:
            raise InvalidToken('The access token is no longer valid.')
        session_id = validated_token.get('session_id')
        if not session_id or session_is_blacklisted(session_id, user.pk):
            raise InvalidToken('The access token is no longer valid.')
        if (
            user.role in {UserAccount.Role.PASSENGER, UserAccount.Role.DRIVER}
            and user.phone_verified_at is None
        ):
            raise InvalidToken('Phone verification is required.')
        return user
