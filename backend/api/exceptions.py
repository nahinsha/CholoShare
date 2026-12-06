import logging
import uuid

from rest_framework import exceptions
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler
from rest_framework.views import set_rollback


logger = logging.getLogger(__name__)


class ContractError(exceptions.APIException):
    status_code = 400
    default_code = 'VALIDATION_ERROR'
    default_detail = 'The request could not be processed.'

    def __init__(self, detail=None, *, code=None, status_code=None, fields=None):
        if status_code is not None:
            self.status_code = status_code
        self.contract_code = code or self.default_code
        self.fields = fields
        super().__init__(detail or self.default_detail, code=self.contract_code)


def _request_id(context):
    request = context.get('request')
    if request is None:
        return str(uuid.uuid4())
    return getattr(request, 'request_id', None) or str(uuid.uuid4())


def _field_errors(detail):
    if isinstance(detail, dict):
        return detail
    return None


def contract_exception_handler(exc, context):
    response = drf_exception_handler(exc, context)
    if response is None:
        logger.exception('Unhandled API exception', exc_info=exc)
        status_code = 500
        code = 'INTERNAL_ERROR'
        message = 'The request could not be completed.'
        fields = None
        set_rollback()
        response = Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    else:
        status_code = response.status_code
        if isinstance(exc, ContractError):
            code = exc.contract_code
            message = str(exc.detail)
            fields = exc.fields if exc.fields is not None else _field_errors(exc.detail)
        else:
            try:
                code = str(exc.get_codes())
            except AttributeError:
                code = 'REQUEST_ERROR'
            if status_code == 401:
                code = 'UNAUTHENTICATED'
                message = 'Authentication is required.'
            elif status_code == 403:
                code = 'FORBIDDEN'
                message = 'This action is not permitted.'
            elif status_code == 404:
                code = 'NOT_FOUND'
                message = 'The requested resource was not found.'
            elif status_code == 409:
                code = 'CONFLICT'
                message = 'The request conflicts with the current state.'
            elif status_code == 429:
                code = 'RATE_LIMITED'
                message = 'The request limit has been reached.'
            elif status_code == 400:
                code = 'VALIDATION_ERROR'
                message = 'The request contains invalid fields.'
            else:
                message = 'The request could not be processed.'
            fields = _field_errors(response.data)

    response.data = {
        'error': {
            'code': code,
            'message': message,
            'fields': fields,
            'request_id': _request_id(context),
        }
    }
    return response
