"""
Docker HEALTHCHECK: is Gunicorn up and is Django answering requests?

Standard library only (the slim image has no curl). Exit 0 = healthy.

- Sends GET /accounts/login/ to the local server with a Host header taken from
  DJANGO_ALLOWED_HOSTS, so Django doesn't reject it (and log a DisallowedHost
  warning) every interval.
- Any response below 500 counts as healthy: with SECURE_SSL_REDIRECT the
  answer is a 301 to HTTPS, which still proves Django handled the request.
  Redirects are not followed.
- Deliberately does not query the database: a database outage should not make
  the orchestrator restart every web container.
"""

import http.client
import os
import sys

PORT = int(os.environ.get("HEALTHCHECK_PORT", "8000"))
PATH = "/accounts/login/"


def host_header():
    for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(","):
        host = host.strip().lstrip(".")  # ".example.com" allows "example.com"
        if host and host != "*":
            return host
    return "localhost"


def main():
    connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=4)
    try:
        connection.request("GET", PATH, headers={"Host": host_header()})
        status = connection.getresponse().status
    except OSError as exc:
        print(f"unhealthy: {exc}")
        return 1
    finally:
        connection.close()
    if status >= 500:
        print(f"unhealthy: HTTP {status}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
