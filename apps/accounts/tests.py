from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse


class AuthenticationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username="testuser",
            password="ExamplePassword123!",
        )

    def test_valid_login_opens_protected_home(self):
        response = self.client.post(
            reverse("login"),
            {"username": "testuser", "password": "ExamplePassword123!"},
        )

        self.assertRedirects(response, reverse("home"))
        self.assertContains(self.client.get(reverse("home")), "Witaj, testuser.")

    def test_invalid_credentials_show_same_generic_message(self):
        get_user_model().objects.create_user(
            username="inactiveuser",
            password="ExamplePassword123!",
            is_active=False,
        )
        error_responses = []
        for username, password in (
            ("testuser", "wrong-password"),
            ("unknown-user", "ExamplePassword123!"),
            ("inactiveuser", "ExamplePassword123!"),
        ):
            with self.subTest(username=username):
                response = self.client.post(
                    reverse("login"),
                    {"username": username, "password": password},
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(
                    response, "Nieprawidłowy login lub hasło.", count=1
                )
                self.assertFalse(response.wsgi_request.user.is_authenticated)
                error_responses.append(response.context["form"].errors.as_json())

        self.assertEqual(error_responses[0], error_responses[1])
        self.assertEqual(error_responses[0], error_responses[2])

    def test_external_next_url_is_ignored(self):
        login_url = f'{reverse("login")}?{urlencode({"next": "https://lowkey_evil.com"})}'

        response = self.client.post(
            login_url,
            {"username": "testuser", "password": "ExamplePassword123!"},
        )

        self.assertRedirects(response, reverse("home"))

    def test_login_rotates_existing_session_key(self):
        session = self.client.session
        session["pre_login_marker"] = "anonymous"
        session.save()
        anonymous_session_key = session.session_key

        response = self.client.post(
            reverse("login"),
            {"username": "testuser", "password": "ExamplePassword123!"},
        )

        self.assertRedirects(response, reverse("home"))
        self.assertNotEqual(anonymous_session_key, self.client.session.session_key)
        self.assertEqual(self.client.session["pre_login_marker"], "anonymous")

    def test_anonymous_user_is_redirected_to_login_then_back_home(self):
        response = self.client.get(reverse("home"))

        self.assertRedirects(
            response,
            f'{reverse("login")}?next={reverse("home")}',
        )
        login_response = self.client.post(
            f'{reverse("login")}?next={reverse("home")}',
            {"username": "testuser", "password": "ExamplePassword123!"},
        )
        self.assertRedirects(login_response, reverse("home"))

    def test_expired_session_requires_login_again(self):
        self.assertEqual(settings.SESSION_COOKIE_AGE, 60 * 60)
        self.client.force_login(self.user)
        session = self.client.session
        session.set_expiry(-1)
        session.save()

        self.assertRedirects(
            self.client.get(reverse("home")),
            f'{reverse("login")}?next={reverse("home")}',
        )

    def test_logout_requires_post_and_ends_session(self):
        self.client.force_login(self.user)

        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.assertContains(self.client.get(reverse("home")), "Witaj, testuser.")
        self.assertRedirects(
            self.client.post(reverse("logout")),
            reverse("login"),
        )
        self.assertRedirects(
            self.client.get(reverse("home")),
            f'{reverse("login")}?next={reverse("home")}',
        )

    def test_logout_post_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)

        self.assertEqual(client.post(reverse("logout")).status_code, 403)
        self.assertContains(client.get(reverse("home")), "Witaj, testuser.")

        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertRedirects(
            client.post(reverse("logout"), {"csrfmiddlewaretoken": token}),
            reverse("login"),
        )
