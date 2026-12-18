"""Outlook-Stellvertreter des Übungsmodus: Postausgang und Posteingang als Dateien im Übungsordner.

Der Outlook-Adapter der App (``webapp.adapters.outlook``) gibt im Übungsmodus jeden Zugriff
hierher weiter. Nichts in diesem Modul spricht COM oder Outlook an.

* Postausgang: Jede «gesendete» Mail, jeder «Entwurf» und jede «Weiterleitung» wird als
  JSON-Datei in ``postausgang/`` abgelegt (Zeitpunkt, Art, Absender, Empfänger, Betreff,
  Text, Namen der Anhänge). Die App erhält dieselbe Antwort wie vom echten Outlook.
* Posteingang: Jede Mail ist ein Ordner in ``posteingang/`` mit ``mail.json`` und den
  Anhängen. Gelesen werden nur Mails im Posteingang; «verschieben» trägt den Zielordner
  in ``mail.json`` ein.
"""
from __future__ import annotations

from datetime import datetime
import html
import json
from pathlib import Path
import re
from threading import Lock

from webapp.adapters.outlook import DraftResult, InboundAttachment, InboundMessage

OUTBOX = 'postausgang'
INBOX = 'posteingang'
INBOX_FOLDER = 'Posteingang'

KIND_SENT = 'gesendet'
KIND_DRAFT = 'Entwurf'
KIND_FORWARD = 'weitergeleitet'


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def plain_text(body_html: str) -> str:
    """Lesbarer Text einer HTML-Mail für die Übungsseite."""
    text = re.sub(r'(?i)<br\s*/?>|</p>|</li>|</tr>|</h\d>', '\n', body_html or '')
    text = re.sub(r'<[^>]+>', '', text)
    lines = [' '.join(line.split()) for line in html.unescape(text).splitlines()]
    return '\n'.join(line for line in lines if line)


class PracticeOutlook:
    """Stellvertreter für ``OutlookDraftAdapter`` und ``OutlookInboxAdapter``."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.outbox = self.root / OUTBOX
        self.inbox = self.root / INBOX
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.read_errors: list[str] = []
        # Mails des vorbereiteten Bestands sind keine Handlung der Testperson.
        self.phase = 'uebung'
        self._lock = Lock()

    # -- Postausgang -----------------------------------------------------------------------

    def _record(self, *, kind, sender_email, recipient_email, subject, body, attachments) -> str:
        with self._lock:
            number = len(list(self.outbox.glob('*.json'))) + 1
            entry_id = f'UEBUNG-{number:05d}'
            record = {'nummer': number, 'entry_id': entry_id, 'zeitpunkt': _now(), 'art': kind,
                      'phase': self.phase, 'absender': sender_email, 'empfaenger': recipient_email,
                      'betreff': subject, 'text': body, 'anhaenge': [Path(str(item)).name for item in attachments]}
            target = self.outbox / f'{number:05d}.json'
            target.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        return entry_id

    def _message(self, kind, *, sender_email, recipient_email, subject, body_html, attachments) -> DraftResult:
        missing = [str(path) for path in attachments if not Path(path).is_file()]
        if missing:
            raise FileNotFoundError('Anhang nicht gefunden: ' + ', '.join(missing))
        entry_id = self._record(kind=kind, sender_email=sender_email, recipient_email=recipient_email,
                                subject=subject, body=plain_text(body_html), attachments=attachments)
        return DraftResult(entry_id=entry_id, encryption_flag_verified=True)

    def create_encrypted_draft(self, *, sender_email, recipient_email, subject, body_html, attachments):
        return self._message(KIND_DRAFT, sender_email=sender_email, recipient_email=recipient_email,
                             subject=subject, body_html=body_html, attachments=attachments)

    def send_encrypted(self, *, sender_email, recipient_email, subject, body_html, attachments):
        return self._message(KIND_SENT, sender_email=sender_email, recipient_email=recipient_email,
                             subject=subject, body_html=body_html, attachments=attachments)

    def sent(self) -> list[dict]:
        """Alles, was im Übungsmodus abgelegt wurde, in der Reihenfolge des Ablegens."""
        records = []
        for path in sorted(self.outbox.glob('*.json')):
            try:
                records.append(json.loads(path.read_text(encoding='utf-8')))
            except (OSError, ValueError):
                continue
        return records

    # -- Posteingang -----------------------------------------------------------------------

    def deliver(self, *, sender_email, subject, received_at: datetime, attachments, body='') -> str:
        """Eine eingehende Mail in den Übungs-Posteingang legen (nur beim Aufbau des Bestands)."""
        with self._lock:
            number = len([path for path in self.inbox.iterdir() if path.is_dir()]) + 1
            entry_id = f'UEBUNG-EINGANG-{number:04d}'
            folder = self.inbox / f'{number:04d}'
            folder.mkdir()
            names = []
            for index, (filename, content) in enumerate(attachments, 1):
                (folder / f'{index:02d}.bin').write_bytes(content)
                names.append(filename)
            mail = {'entry_id': entry_id, 'internet_message_id': f'<{entry_id.lower()}@example.invalid>',
                    'absender': sender_email, 'betreff': subject, 'empfangen': received_at.isoformat(timespec='seconds'),
                    'text': body, 'anhaenge': names, 'ordner': INBOX_FOLDER, 'verschoben': ''}
            (folder / 'mail.json').write_text(json.dumps(mail, ensure_ascii=False, indent=2), encoding='utf-8')
        return entry_id

    def _mails(self):
        for folder in sorted(path for path in self.inbox.iterdir() if path.is_dir()):
            path = folder / 'mail.json'
            if path.is_file():
                yield folder, json.loads(path.read_text(encoding='utf-8'))

    def inbox_mails(self) -> list[dict]:
        return [mail for _folder, mail in self._mails()]

    def read_messages(self, *, mailbox_name: str = '', limit: int = 1000) -> list[InboundMessage]:
        self.read_errors = []
        messages = []
        for folder, mail in self._mails():
            if mail['ordner'] != INBOX_FOLDER:
                continue
            attachments = tuple(InboundAttachment(index, name, (folder / f'{index:02d}.bin').read_bytes())
                                for index, name in enumerate(mail['anhaenge'], 1))
            messages.append(InboundMessage(
                entry_id=mail['entry_id'], internet_message_id=mail['internet_message_id'],
                sender_email=mail['absender'], subject=mail['betreff'],
                received_at=datetime.fromisoformat(mail['empfangen']), attachments=attachments,
                body_text=mail['text']))
        messages.sort(key=lambda message: message.received_at, reverse=True)
        return messages[:limit]

    def _find(self, entry_id):
        for folder, mail in self._mails():
            if entry_id in (mail['entry_id'], mail.get('verschoben_id', '')):
                return folder, mail
        raise LookupError('Die Übungsmail wurde nicht gefunden.')

    def move_message(self, *, mailbox_name: str = '', entry_id: str, target_folder: str) -> str:
        with self._lock:
            folder, mail = self._find(entry_id)
            mail['ordner'] = target_folder
            mail['verschoben'] = _now()
            mail['verschoben_id'] = mail['entry_id'] + '-VERSCHOBEN'
            (folder / 'mail.json').write_text(json.dumps(mail, ensure_ascii=False, indent=2), encoding='utf-8')
        return mail['verschoben_id']

    def forward_for_processing(self, *, mailbox_name='', entry_id, recipient_email, subject, body_text,
                               attachment_indices, attachment_manifest, token):
        _folder, mail = self._find(entry_id)
        names = [mail['anhaenge'][index - 1] for index in attachment_indices if 0 < index <= len(mail['anhaenge'])]
        return self._record(kind=KIND_FORWARD, sender_email='', recipient_email=recipient_email,
                            subject=subject, body=body_text, attachments=names)
