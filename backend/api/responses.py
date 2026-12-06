from rest_framework.response import Response


def success(data, *, status=200, meta=None, headers=None):
    return Response(
        {'data': data, 'meta': {} if meta is None else meta},
        status=status,
        headers=headers,
    )
