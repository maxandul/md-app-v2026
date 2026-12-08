"""Offline COM contract for selected attachments and Send outcome classification."""
import hashlib
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from tests import test_outlook_read as read_tests
from webapp.adapters.outlook import (OutlookInboxAdapter, ForwardNotSubmittedError,
    ForwardOutcomeUnknownError, PR_MD_FORWARD, PR_SECURITY_FLAGS, SECFLAG_ENCRYPTED)


class MutableAttachments(read_tests.Items):
    def Remove(self, index):
        self.values.pop(index-1)
        self.Count=len(self.values)


class OutlookForwardTest(TestCase):
    def call_forward(self, *, send_error=None, save_error=None, changed=False):
        pdf=SimpleNamespace(FileName='Probezeit.pdf',SaveAsFile=lambda p: Path(p).write_bytes(b'original'))
        other=SimpleNamespace(FileName='Ausblick.pdf')
        self.properties={}
        self.notice=SimpleNamespace(Attachments=MutableAttachments([pdf,other]),
            PropertyAccessor=SimpleNamespace(SetProperty=lambda k,v:self.properties.update({k:v}),
                GetProperty=lambda k:self.properties.get(k)), EntryID='saved-notice',
            Send=Mock(side_effect=send_error),Save=Mock(side_effect=save_error),Delete=Mock())
        self.original=SimpleNamespace(Attachments=read_tests.Items([pdf,other]),Forward=Mock(return_value=self.notice))
        namespace=SimpleNamespace(GetItemFromID=Mock(return_value=self.original))
        com=ModuleType('pythoncom');com.CoInitialize=Mock();com.CoUninitialize=Mock()
        win=ModuleType('win32com');win.__path__=[]
        client=ModuleType('win32com.client');win.client=client
        client.Dispatch=Mock(return_value=SimpleNamespace(GetNamespace=lambda _: namespace))
        manifest=[{'index':1,'name':'Probezeit.pdf','sha256':hashlib.sha256(b'changed' if changed else b'original').hexdigest()}]
        with patch.dict('sys.modules',{'pythoncom':com,'win32com':win,'win32com.client':client}), patch(
            'webapp.adapters.outlook._resolve_inbox',return_value=SimpleNamespace(Store=SimpleNamespace(StoreID='store'))):
            return OutlookInboxAdapter().forward_for_processing(mailbox_name='HR',entry_id='original',
                recipient_email='hr@example.invalid',subject='Probezeit weiterführen',body_text='Auftrag pro Datei',
                attachment_indices=[1],attachment_manifest=manifest,token='notice-token')

    def test_selected_original_attachments_marker_and_encryption_are_saved_before_send(self):
        self.assertEqual(self.call_forward(),'saved-notice')
        self.assertEqual([a.FileName for a in self.notice.Attachments.values],['Probezeit.pdf'])
        self.assertEqual(self.original.Attachments.Count,2)
        self.assertEqual(self.notice.To,'hr@example.invalid')
        self.assertEqual((self.notice.CC,self.notice.BCC),('',''))
        self.assertEqual(self.notice.Body,'Auftrag pro Datei')
        self.assertEqual(self.properties[PR_MD_FORWARD],'notice-token')
        self.assertEqual(self.properties[PR_SECURITY_FLAGS],SECFLAG_ENCRYPTED)
        self.notice.Save.assert_called_once();self.notice.Send.assert_called_once()

    def test_error_during_send_never_deletes_or_claims_non_submission(self):
        with self.assertRaises(ForwardOutcomeUnknownError):self.call_forward(send_error=RuntimeError('Verbindung unterbrochen'))
        self.notice.Delete.assert_not_called()

    def test_error_before_send_is_definitely_not_submitted(self):
        with self.assertRaises(ForwardNotSubmittedError):self.call_forward(save_error=RuntimeError('Speichern fehlgeschlagen'))
        self.notice.Send.assert_not_called();self.notice.Delete.assert_called_once()

    def test_changed_original_never_creates_a_notice(self):
        with self.assertRaises(ForwardNotSubmittedError):self.call_forward(changed=True)
        self.original.Forward.assert_not_called()

    def test_generated_notice_is_excluded_before_reading_any_attachments(self):
        message=read_tests.mail([SimpleNamespace(FileName='Probezeit.pdf',SaveAsFile=Mock(side_effect=AssertionError('must not read')))])
        message.PropertyAccessor=SimpleNamespace(GetProperty=lambda key:'notice-token' if key==PR_MD_FORWARD else '')
        messages,adapter=read_tests.OutlookReadTest.run_scan(self,[message])
        self.assertEqual(messages,[])
        self.assertEqual(adapter.read_errors,[])
