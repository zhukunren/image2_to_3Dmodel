import unittest
from unittest.mock import Mock

from backend.services.auth_service import (
    MAX_PASSWORD_LENGTH,
    AuthService,
    AuthenticationError,
    _password_hash,
    _password_matches,
)


class AuthServiceTests(unittest.TestCase):
    def test_registration_rejects_excessively_long_passwords_before_hashing(self):
        service = AuthService.__new__(AuthService)
        service.users = Mock()
        with self.assertRaisesRegex(AuthenticationError, "password_too_long"):
            service.register("operator@example.test", "x" * (MAX_PASSWORD_LENGTH + 1))
        service.users.get_by_email.assert_not_called()

    def test_hash_matching_rejects_unbounded_password_and_iterations(self):
        encoded = _password_hash("password-123")
        self.assertTrue(_password_matches("password-123", encoded))
        self.assertFalse(_password_matches("x" * (MAX_PASSWORD_LENGTH + 1), encoded))
        malformed = encoded.replace("310000", "1000001", 1)
        self.assertFalse(_password_matches("password-123", malformed))


if __name__ == "__main__":
    unittest.main()
