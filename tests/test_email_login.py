"""Exercise the email login messages against the bundled protobuf schema."""

import unittest
from unittest.mock import patch

from custom_components.tion import api


class EmailLoginTest(unittest.IsolatedAsyncioTestCase):
    async def test_email_login(self):
        def reply(session, service, method, request, response_class):
            response = response_class()
            if method == "GetConfirmationCode":
                self.assertEqual(request.captchatoken, "captcha")
                self.assertEqual(request.confirmationcodetype, api.CONFIRMATION_LOGIN)
                self.email_hash = request.emailchallengecode
                response.emailtoken.SetInParent()
            elif method == "CheckConfirmationCode":
                self.assertTrue(request.HasField("emailtoken"))
                self.assertEqual(request.confirmationcode, 123456)
                self.assertEqual(api._sha256(request.emailvirificationcode), self.email_hash)
                self.password_hash = request.passwordchallengecode
                response.logintoken.SetInParent()
            else:
                self.assertEqual(method, "GetToken")
                self.assertTrue(request.HasField("logintoken"))
                self.assertEqual(api._sha256(request.passwordvirificationcode), self.password_hash)
                response.token.refreshtoken = "refresh"
            return response

        with patch.object(api, "call", side_effect=reply):
            email_token, challenge = await api.login_get_confirmation_code(
                None, "user@example.invalid", "password", "captcha"
            )
            login_token, challenge = await api.login_check_confirmation_code(
                None, email_token, challenge, "123456"
            )
            tokens = await api.login_get_token(None, login_token, challenge)
            self.assertEqual(tokens.refresh_token, "refresh")
