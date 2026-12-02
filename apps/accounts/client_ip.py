"""
Client IP address for login throttling (settings.AXES_CLIENT_IP_CALLABLE).

By default this is the TCP connection address (REMOTE_ADDR).
X-Forwarded-For is client-controlled: trusting it blindly would let an
attacker send a new fake IP with every attempt and never be throttled.

Behind reverse proxies, set DJANGO_TRUSTED_PROXY_COUNT to the exact number
of proxies you control. Each appends the address it received the request
from, so the client's real address is the entry added by the outermost
trusted proxy: the Nth entry from the right. Anything further left was sent
by the client and is ignored. If the header has fewer entries than expected,
the proxies aren't set up as declared and the connection address is used.
"""

import ipaddress

from django.conf import settings


def get_client_ip(request):
    remote_addr = request.META.get("REMOTE_ADDR")
    proxy_count = settings.TRUSTED_PROXY_COUNT
    if proxy_count <= 0:
        return remote_addr

    forwarded = [part.strip() for part in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")]
    forwarded = [part for part in forwarded if part]
    if len(forwarded) < proxy_count:
        return remote_addr
    candidate = forwarded[-proxy_count]
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return remote_addr
    return candidate
