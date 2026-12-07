"""Explicitly opt-in development OTP sink; never usable in production."""

import sys

from django.conf import settings


class DevelopmentConsoleOtpSink:
    def deliver(self, *, phone, code, purpose):
        if not settings.DEBUG or not settings.OTP_DEVELOPMENT_SINK_ENABLED:
            raise RuntimeError('The simulated OTP sink is development-only and disabled.')
        sys.stderr.write(
            f'[CHOLOSHARE DEVELOPMENT OTP] purpose={purpose} phone={phone} code={code}\n'
        )
        sys.stderr.flush()
