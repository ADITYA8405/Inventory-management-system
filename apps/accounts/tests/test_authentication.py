from django.contrib.auth import SESSION_KEY
from django.test import Client, TestCase
from django.urls import reverse

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE

from .helpers import PASSWORD, make_user

LOGIN_URL = "/accounts/login/"
LOGOUT_URL = "/accounts/logout/"
INVALID_LOGIN = "Please enter a correct username and password"


class RouteTests(TestCase):
    def test_routes_resolve_to_expected_paths(self):
        self.assertEqual(reverse("login"), LOGIN_URL)
        self.assertEqual(reverse("logout"), LOGOUT_URL)
        self.assertEqual(reverse("home"), "/")


class LoginTests(TestCase):
    def setUp(self):
        self.user = make_user("alice", role=SALES_EMPLOYEE)

    def test_login_page_renders_form_with_csrf(self):
        response = self.client.get(LOGIN_URL)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "accounts/login.html")
        self.assertContains(response, "csrfmiddlewaretoken")
        self.assertContains(response, 'name="username"')
        self.assertContains(response, 'type="password"')

    def test_login_succeeds_with_valid_credentials(self):
        response = self.client.post(LOGIN_URL, {"username": "alice", "password": PASSWORD})
        self.assertRedirects(response, "/")
        self.assertEqual(int(self.client.session[SESSION_KEY]), self.user.pk)

    def test_login_fails_with_wrong_password(self):
        response = self.client.post(LOGIN_URL, {"username": "alice", "password": "wrong-password"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, INVALID_LOGIN)
        self.assertNotIn(SESSION_KEY, self.client.session)
        # The submitted password is never echoed back.
        self.assertNotContains(response, "wrong-password")

    def test_unknown_user_gets_same_generic_error(self):
        response = self.client.post(LOGIN_URL, {"username": "nobody", "password": PASSWORD})
        self.assertContains(response, INVALID_LOGIN)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_inactive_user_cannot_log_in(self):
        self.user.is_active = False
        self.user.save()
        response = self.client.post(LOGIN_URL, {"username": "alice", "password": PASSWORD})
        self.assertContains(response, INVALID_LOGIN)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_login_redirects_to_safe_next_url(self):
        response = self.client.post(
            LOGIN_URL, {"username": "alice", "password": PASSWORD, "next": "/?from=login"}
        )
        self.assertRedirects(response, "/?from=login")

    def test_login_ignores_external_next_url(self):
        response = self.client.post(
            LOGIN_URL, {"username": "alice", "password": PASSWORD, "next": "https://evil.example/"}
        )
        self.assertRedirects(response, "/")

    def test_login_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        response = client.post(LOGIN_URL, {"username": "alice", "password": PASSWORD})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(SESSION_KEY, client.session)

    def test_logged_in_user_visiting_login_is_sent_home(self):
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get(LOGIN_URL), "/")

    def test_password_is_stored_hashed(self):
        self.assertNotEqual(self.user.password, PASSWORD)
        self.assertTrue(self.user.password.startswith("pbkdf2_sha256$"))


class LandingPageTests(TestCase):
    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get("/")
        self.assertRedirects(response, f"{LOGIN_URL}?next=/")

    def test_authenticated_user_sees_username_and_role(self):
        user = make_user("bob", role=ADMINISTRATOR)
        self.client.force_login(user)
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "bob")
        self.assertContains(response, ADMINISTRATOR)
        self.assertContains(response, f'action="{LOGOUT_URL}"')

    def test_user_without_role_sees_no_role_message(self):
        self.client.force_login(make_user("carol"))
        self.assertContains(self.client.get("/"), "No role assigned")


class LogoutTests(TestCase):
    def setUp(self):
        self.user = make_user("dave", role=SALES_EMPLOYEE)

    def test_logout_post_ends_session(self):
        self.client.force_login(self.user)
        response = self.client.post(LOGOUT_URL)
        self.assertRedirects(response, LOGIN_URL)
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertRedirects(self.client.get("/"), f"{LOGIN_URL}?next=/")

    def test_logout_via_get_is_not_allowed(self):
        self.client.force_login(self.user)
        response = self.client.get(LOGOUT_URL)
        self.assertEqual(response.status_code, 405)
        self.assertIn(SESSION_KEY, self.client.session)

    def test_logout_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(LOGOUT_URL)
        self.assertEqual(response.status_code, 403)
        self.assertIn(SESSION_KEY, client.session)
