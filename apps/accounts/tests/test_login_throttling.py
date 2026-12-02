"""
Login throttling (django-axes 9.1, database handler) on both login pages.

Configured behaviour, as these tests establish it:
- Failures are counted per username + client IP, in PostgreSQL.
- Failures 1-4 show the normal "wrong username or password" form (200).
- The 5th failure is rejected with the lockout page (HTTP 429), and so is
  every attempt for that username + IP for the next 15 minutes, including
  the correct password. Attempts made during the lockout aren't counted and
  don't extend it.
- A successful login before the limit clears the count.
- The client IP is the connection address; X-Forwarded-For is ignored unless
  DJANGO_TRUSTED_PROXY_COUNT is set.

Time is controlled by freezing axes' clock (axes.handlers.proxy.now, where
every attempt is time-stamped); no sleeping.
"""

import datetime
from unittest import mock

from axes.models import AccessAttempt
from django.contrib.auth import SESSION_KEY
from django.contrib.sessions.models import Session
from django.db import connection
from django.test import Client, RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.accounts.client_ip import get_client_ip
from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE

from .helpers import PASSWORD, make_user

LOGIN = "/accounts/login/"
ADMIN_LOGIN = "/admin/login/"
LOCKOUT_MESSAGE = "Too many failed sign-in attempts. Please try again in 15 minutes."
IP = "203.0.113.10"
OTHER_IP = "203.0.113.20"


def frozen_axes_clock(when):
    """Every attempt axes records is stamped with `when`."""
    return mock.patch("axes.handlers.proxy.now", return_value=when)


class LoginThrottleTests:
    """Scenarios shared by both login pages. Subclasses set the endpoint."""

    url = None
    next_url = None
    success_url = None
    invalid_message = None

    def setUp(self):
        self.client = Client()

    def post(self, password="wrong-password", username=None, ip=IP, client=None, **extra):
        client = client or self.client
        data = {"username": username or self.username, "password": password, "next": self.next_url}
        return client.post(self.url, data, REMOTE_ADDR=ip, **extra)

    def fail(self, times, **kwargs):
        return [self.post(**kwargs) for _ in range(times)]

    def failures(self, username=None, ip=IP):
        attempt = AccessAttempt.objects.filter(username=username or self.username, ip_address=ip).first()
        return attempt.failures_since_start if attempt else 0

    def assertLockedOut(self, response):
        self.assertEqual(response.status_code, 429)
        self.assertTemplateUsed(response, "accounts/locked_out.html")
        self.assertContains(response, LOCKOUT_MESSAGE, status_code=429)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def assertLoggedIn(self, response, client=None):
        self.assertRedirects(response, self.success_url, fetch_redirect_response=False)
        self.assertEqual(int((client or self.client).session[SESSION_KEY]), self.user.pk)

    # 1, 2. Failures are recorded; the limit locks out with HTTP 429.
    def test_fifth_failure_locks_out_with_429(self):
        responses = self.fail(4)
        for number, response in enumerate(responses, start=1):
            with self.subTest(attempt=number):
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, self.invalid_message)
        self.assertEqual(self.failures(), 4)

        fifth = self.post()
        self.assertLockedOut(fifth)
        self.assertEqual(self.failures(), 5)
        self.assertLockedOut(self.post())  # and the next attempt too
        self.assertEqual(self.failures(), 5)  # attempts during a lockout aren't counted

    def test_lockout_page_reveals_nothing(self):
        self.fail(4)
        response = self.post(password="s3cret-guess-PW")
        self.assertLockedOut(response)
        body = response.content.decode()
        for secret in (self.username, "s3cret-guess-PW", "wrong-password"):
            self.assertNotIn(secret, body)

    # 3. The correct password doesn't get through an active lockout.
    def test_correct_password_cannot_bypass_lockout(self):
        self.fail(5)
        attempt_time = AccessAttempt.objects.get().attempt_time
        response = self.post(password=PASSWORD)
        self.assertLockedOut(response)
        self.assertEqual(self.failures(), 5)
        self.assertEqual(AccessAttempt.objects.get().attempt_time, attempt_time)  # window not extended

    # 4. Only this username + IP pair is locked.
    def test_same_username_from_another_ip_can_log_in(self):
        self.fail(5)
        other = Client()
        self.assertLoggedIn(self.post(password=PASSWORD, ip=OTHER_IP, client=other), client=other)

    def test_other_usernames_from_the_same_ip_are_unaffected(self):
        self.fail(5)
        response = self.post(username="someone-else")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.failures("someone-else"), 1)

    # 5. Unknown usernames behave exactly like real ones.
    def test_unknown_username_gets_identical_behaviour(self):
        known = [self.post().status_code for _ in range(5)]
        unknown_responses = [self.post(username="no-such-user", ip=OTHER_IP) for _ in range(5)]
        self.assertEqual([r.status_code for r in unknown_responses], known)
        self.assertEqual(known, [200, 200, 200, 200, 429])
        self.assertContains(unknown_responses[0], self.invalid_message)
        self.assertEqual(self.failures("no-such-user", OTHER_IP), 5)
        # The lockout pages are byte-for-byte identical.
        self.assertEqual(unknown_responses[-1].content, self.post().content)

    # 6. Success before the limit resets the count.
    def test_success_before_limit_resets_failures(self):
        self.fail(4)
        self.assertLoggedIn(self.post(password=PASSWORD))
        self.assertEqual(self.failures(), 0)
        self.client.logout()
        responses = self.fail(4)  # a fresh allowance of four
        self.assertEqual([r.status_code for r in responses], [200, 200, 200, 200])
        self.assertLockedOut(self.post())

    # 7. The lockout lifts after 15 minutes (frozen clock).
    def test_lockout_expires_after_fifteen_minutes(self):
        start = timezone.now()
        with frozen_axes_clock(start):
            self.fail(5)
        with frozen_axes_clock(start + datetime.timedelta(minutes=14, seconds=59)):
            self.assertLockedOut(self.post(password=PASSWORD))
        with frozen_axes_clock(start + datetime.timedelta(minutes=15, seconds=1)):
            self.assertLoggedIn(self.post(password=PASSWORD))

    def test_retrying_during_lockout_does_not_extend_it(self):
        start = timezone.now()
        with frozen_axes_clock(start):
            self.fail(5)
        with frozen_axes_clock(start + datetime.timedelta(minutes=10)):
            self.assertLockedOut(self.post())
            self.assertLockedOut(self.post(password=PASSWORD))
        with frozen_axes_clock(start + datetime.timedelta(minutes=15, seconds=1)):
            self.assertLoggedIn(self.post(password=PASSWORD))

    # 8. A client-supplied X-Forwarded-For doesn't change the tracked IP.
    def test_spoofed_forwarded_for_does_not_bypass_limit(self):
        for n in range(4):
            self.assertEqual(self.post(HTTP_X_FORWARDED_FOR=f"198.51.100.{n}").status_code, 200)
        self.assertLockedOut(self.post(HTTP_X_FORWARDED_FOR="198.51.100.99"))
        self.assertLockedOut(self.post(password=PASSWORD, HTTP_X_FORWARDED_FOR="192.0.2.1"))
        self.assertEqual(list(AccessAttempt.objects.values_list("ip_address", flat=True)), [IP])

    # 9. CSRF is still enforced first; a rejected request isn't counted.
    def test_csrf_still_required(self):
        client = Client(enforce_csrf_checks=True)
        response = self.post(client=client)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.failures(), 0)
        client.get(self.url)  # obtain a token like a browser does
        token = client.cookies["csrftoken"].value

        def post_with_token(password):
            return client.post(self.url, {"username": self.username, "password": password,
                                          "next": self.next_url, "csrfmiddlewaretoken": token},
                               REMOTE_ADDR=IP)

        self.assertEqual(post_with_token("wrong-password").status_code, 200)
        self.assertEqual(self.failures(), 1)
        self.assertLoggedIn(post_with_token(PASSWORD), client=client)

    # Shared storage: separate clients see the same PostgreSQL-backed count.
    def test_attempts_are_shared_across_clients_in_postgresql(self):
        self.assertEqual(connection.vendor, "postgresql")
        first, second = Client(), Client()
        self.fail(3, client=first)
        self.fail(1, client=second)
        self.assertEqual(AccessAttempt.objects.get(username=self.username, ip_address=IP)
                         .failures_since_start, 4)
        self.assertLockedOut(self.post(client=Client()))  # a third, brand-new client

    # 10. Normal sign-in still works.
    def test_successful_login_unchanged(self):
        self.assertLoggedIn(self.post(password=PASSWORD))
        self.assertFalse(AccessAttempt.objects.exists())


class AccountsLoginThrottleTests(LoginThrottleTests, TestCase):
    url = LOGIN
    next_url = "/"
    success_url = "/"
    invalid_message = "Please enter a correct username and password"

    def setUp(self):
        super().setUp()
        self.user = make_user("alice", role=SALES_EMPLOYEE)
        self.username = "alice"


class AdminLoginThrottleTests(LoginThrottleTests, TestCase):
    url = ADMIN_LOGIN
    next_url = "/admin/"
    success_url = "/admin/"
    invalid_message = "Please enter the correct username and password for a staff account"

    def setUp(self):
        super().setUp()
        self.user = make_user("boss", role=ADMINISTRATOR)
        self.username = "boss"

    def test_lockout_applies_across_both_login_pages(self):
        self.fail(5)  # on /admin/login/
        response = self.client.post(LOGIN, {"username": "boss", "password": PASSWORD}, REMOTE_ADDR=IP)
        self.assertLockedOut(response)


class ClientIpTests(TestCase):
    def request(self, remote="10.0.0.5", forwarded=None):
        meta = {"REMOTE_ADDR": remote}
        if forwarded is not None:
            meta["HTTP_X_FORWARDED_FOR"] = forwarded
        return RequestFactory().post(LOGIN, **meta)

    def test_default_uses_connection_address_only(self):
        self.assertEqual(get_client_ip(self.request(forwarded="1.2.3.4")), "10.0.0.5")
        self.assertEqual(get_client_ip(self.request()), "10.0.0.5")

    @override_settings(TRUSTED_PROXY_COUNT=1)
    def test_one_trusted_proxy(self):
        # The proxy appended the real client (198.51.100.7); the client spoofed the rest.
        self.assertEqual(get_client_ip(self.request(forwarded="6.6.6.6, 198.51.100.7")), "198.51.100.7")
        self.assertEqual(get_client_ip(self.request(forwarded="198.51.100.7")), "198.51.100.7")
        self.assertEqual(get_client_ip(self.request(forwarded="2001:db8::1")), "2001:db8::1")

    @override_settings(TRUSTED_PROXY_COUNT=2)
    def test_two_trusted_proxies(self):
        forwarded = "6.6.6.6, 198.51.100.7, 10.1.1.1"  # spoofed, real client, inner proxy
        self.assertEqual(get_client_ip(self.request(forwarded=forwarded)), "198.51.100.7")

    @override_settings(TRUSTED_PROXY_COUNT=2)
    def test_misconfigured_or_invalid_header_falls_back(self):
        self.assertEqual(get_client_ip(self.request(forwarded="198.51.100.7")), "10.0.0.5")  # too short
        self.assertEqual(get_client_ip(self.request()), "10.0.0.5")  # missing
        self.assertEqual(get_client_ip(self.request(forwarded="not-an-ip, 10.1.1.1")), "10.0.0.5")

    @override_settings(TRUSTED_PROXY_COUNT=1)
    def test_behind_a_proxy_clients_are_tracked_separately(self):
        make_user("alice", role=SALES_EMPLOYEE)
        proxy = "10.0.0.1"
        for _ in range(5):
            self.client.post(LOGIN, {"username": "alice", "password": "nope"},
                             REMOTE_ADDR=proxy, HTTP_X_FORWARDED_FOR="198.51.100.7")
        colleague = Client()
        response = colleague.post(LOGIN, {"username": "alice", "password": PASSWORD},
                                  REMOTE_ADDR=proxy, HTTP_X_FORWARDED_FOR="198.51.100.8")
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertEqual(list(AccessAttempt.objects.values_list("ip_address", flat=True)),
                         ["198.51.100.7"])


class SessionSettingsTests(TestCase):
    def test_session_lasts_ten_hours_and_ends_with_browser(self):
        user = make_user("alice", role=SALES_EMPLOYEE)
        before = timezone.now()
        response = self.client.post(LOGIN, {"username": "alice", "password": PASSWORD})
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        cookie = response.cookies["sessionid"]
        self.assertEqual(cookie["max-age"], "")   # browser-session cookie...
        self.assertEqual(cookie["expires"], "")
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        session = Session.objects.get(session_key=cookie.value)  # ...but the server stops at 10 h
        expected = before + datetime.timedelta(hours=10)
        self.assertLess(abs((session.expire_date - expected).total_seconds()), 60)
        self.assertEqual(int(session.get_decoded()[SESSION_KEY]), user.pk)

    def test_session_key_rotates_at_login(self):
        make_user("alice", role=SALES_EMPLOYEE)
        self.client.get(LOGIN)
        session = self.client.session
        session["probe"] = 1
        session.save()
        before = session.session_key
        self.client.post(LOGIN, {"username": "alice", "password": PASSWORD})
        self.assertNotEqual(self.client.session.session_key, before)  # no session fixation

    def test_expiry_counts_from_sign_in_not_activity(self):
        make_user("alice", role=SALES_EMPLOYEE)
        self.client.post(LOGIN, {"username": "alice", "password": PASSWORD})
        key = self.client.session.session_key
        expires = Session.objects.get(session_key=key).expire_date
        self.client.get("/")
        self.assertEqual(Session.objects.get(session_key=key).expire_date, expires)
