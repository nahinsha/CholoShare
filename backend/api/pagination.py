from django.core import signing
from django.db.models import Q
from rest_framework.exceptions import ValidationError


DEFAULT_PAGE_SIZE = 50


def cursor_page(queryset, request, *, timestamp_field='created_at', page_size=DEFAULT_PAGE_SIZE):
    raw_limit = request.query_params.get('limit')
    if raw_limit is not None:
        try:
            page_size = int(raw_limit)
        except (TypeError, ValueError) as exc:
            raise ValidationError({'limit': ['Must be a positive integer.']}) from exc
        if page_size < 1:
            raise ValidationError({'limit': ['Must be a positive integer.']})

    token = request.query_params.get('cursor')
    if token:
        try:
            data = signing.loads(token, salt='choloshares.cursor.v1')
            created_at = data['created_at']
            object_id = int(data['id'])
        except (signing.BadSignature, KeyError, TypeError, ValueError) as exc:
            raise ValidationError({'cursor': ['Invalid cursor.']}) from exc
        queryset = queryset.filter(
            Q(**{f'{timestamp_field}__lt': created_at})
            | Q(**{timestamp_field: created_at, 'id__lt': object_id})
        )

    rows = list(queryset.order_by(f'-{timestamp_field}', '-id')[:page_size + 1])
    has_next = len(rows) > page_size
    rows = rows[:page_size]
    next_cursor = None
    if has_next and rows:
        last = rows[-1]
        next_cursor = signing.dumps(
            {'created_at': getattr(last, timestamp_field).isoformat(), 'id': str(last.pk)},
            salt='choloshares.cursor.v1',
            compress=True,
        )
    return rows, next_cursor
