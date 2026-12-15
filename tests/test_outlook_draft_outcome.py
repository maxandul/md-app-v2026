"""Offline COM contract: does a failed encrypted message leave something behind in Outlook?"""
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from webapp.adapters.outlook import (EncryptionVerificationError, OutlookDraftAdapter, OutlookUnavailableError,
                                     PR_SECURITY_FLAGS, SECFLAG_ENCRYPTED)


class DraftOutcomeTest(TestCase):
    def call(self, method='send_encrypted', *, dispatch_error=None, save_error=None, send_error=None,
             delete_error=None, encrypted=True):
        properties = {}
        self.mail = SimpleNamespace(
            Attachments=SimpleNamespace(Add=Mock()), EntryID='entry-1',
            PropertyAccessor=SimpleNamespace(
                SetProperty=lambda key, value: properties.update({key: value if encrypted else 0}),
                GetProperty=lambda key: properties.get(key)),
            Save=Mock(side_effect=save_error), Send=Mock(side_effect=send_error), Delete=Mock(side_effect=delete_error))
        com = ModuleType('pythoncom')
        com.CoInitialize = Mock()
        com.CoUninitialize = Mock()
        win = ModuleType('win32com')
        win.__path__ = []
        client = ModuleType('win32com.client')
        win.client = client
        client.Dispatch = Mock(side_effect=dispatch_error,
                               return_value=SimpleNamespace(CreateItem=Mock(return_value=self.mail)))
        with patch.dict('sys.modules', {'pythoncom': com, 'win32com': win, 'win32com.client': client}):
            result = getattr(OutlookDraftAdapter(), method)(
                sender_email='hr@example.invalid', recipient_email='person@example.invalid', subject='Betreff',
                body_html='<p>Text</p>', attachments=[])
        self.assertEqual(properties[PR_SECURITY_FLAGS], SECFLAG_ENCRYPTED)
        return result

    def failure(self, method='send_encrypted', **errors) -> OutlookUnavailableError:
        with self.assertRaises(OutlookUnavailableError) as raised:
            self.call(method, **errors)
        return raised.exception

    def test_success_is_saved_encrypted_and_sent(self):
        result = self.call()
        self.assertEqual((result.entry_id, result.encryption_flag_verified), ('entry-1', True))
        self.mail.Send.assert_called_once()
        self.assertEqual(self.call('create_encrypted_draft').entry_id, 'entry-1')
        self.mail.Send.assert_not_called()

    def test_outlook_not_reachable_leaves_nothing(self):
        self.assertFalse(self.failure(dispatch_error=RuntimeError('Outlook läuft nicht')).outcome_uncertain)
        self.assertFalse(OutlookUnavailableError('pywin32 fehlt').outcome_uncertain)

    def test_error_while_saving_with_the_draft_removed_leaves_nothing(self):
        error = self.failure('create_encrypted_draft', save_error=RuntimeError('Speichern fehlgeschlagen'))
        self.assertFalse(error.outcome_uncertain)
        self.mail.Delete.assert_called_once()
        self.mail.Send.assert_not_called()

    def test_draft_that_cannot_be_removed_may_still_exist(self):
        error = self.failure('create_encrypted_draft', save_error=RuntimeError('Speichern fehlgeschlagen'),
                             delete_error=RuntimeError('Löschen fehlgeschlagen'))
        self.assertTrue(error.outcome_uncertain)

    def test_error_during_send_is_never_a_safe_failure(self):
        # Outlook may have handed the message over before it raised, whatever Delete says afterwards.
        self.assertTrue(self.failure(send_error=RuntimeError('Verbindung unterbrochen')).outcome_uncertain)
        self.assertTrue(self.failure(send_error=RuntimeError('Verbindung unterbrochen'),
                                     delete_error=RuntimeError('schon unterwegs')).outcome_uncertain)

    def test_unconfirmed_encryption_stays_its_own_error(self):
        with self.assertRaises(EncryptionVerificationError):
            self.call(encrypted=False)
        self.mail.Send.assert_not_called()
        self.mail.Delete.assert_called_once()
