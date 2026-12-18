"""Gekapselte Outlook-COM-Anbindung für S/MIME-Versand und Postfacheingang."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory


PR_SECURITY_FLAGS = "http://schemas.microsoft.com/mapi/proptag/0x6E010003"
SECFLAG_ENCRYPTED = 0x1
PR_MD_FORWARD = 'http://schemas.microsoft.com/mapi/string/{00020329-0000-0000-C000-000000000046}/MDAppForwardToken'
PR_MD_FORWARD_HEADER = 'http://schemas.microsoft.com/mapi/string/{00020386-0000-0000-C000-000000000046}/X-MD-App-Forward'


class ForwardNotSubmittedError(RuntimeError):
    """Failure before Outlook Send; safe to prepare a new attempt."""


class ForwardOutcomeUnknownError(RuntimeError):
    """Send was started; inspect Outlook before any retry."""


class OutlookUnavailableError(RuntimeError):
    """Outlook beziehungsweise pywin32 steht nicht zur Verfügung.

    ``outcome_uncertain`` ist gesetzt, wenn Outlook erst fehlschlug, nachdem die
    Nachricht zum Senden übergeben war, oder wenn ein gespeicherter Entwurf nicht
    mehr entfernt werden konnte: Die Nachricht kann dann trotz Fehler existieren.
    """

    outcome_uncertain = False


class EncryptionVerificationError(RuntimeError):
    """Der Entwurf weist nach dem Speichern kein Verschlüsselungsflag auf."""


@dataclass(frozen=True)
class DraftResult:
    entry_id: str
    encryption_flag_verified: bool


@dataclass(frozen=True)
class InboundAttachment:
    index: int
    filename: str
    content: bytes
    is_inline: bool = False


@dataclass(frozen=True)
class InboundMessage:
    entry_id: str
    internet_message_id: str
    sender_email: str
    subject: str
    received_at: datetime
    attachments: tuple[InboundAttachment, ...]
    body_text: str | None = None
    body_read_error: str = ''
    generated_notice: bool = False


def _embedded_image(attachment, filename):
    if Path(filename).suffix.lower() not in {'.png', '.jpg', '.jpeg', '.gif', '.bmp'}:
        return False
    try:
        accessor = attachment.PropertyAccessor
        hidden = accessor.GetProperty('http://schemas.microsoft.com/mapi/proptag/0x7FFE000B')
        cid = accessor.GetProperty('http://schemas.microsoft.com/mapi/proptag/0x3712001E')
        return hidden is True and bool(cid)
    except Exception:
        return False


def _sender_email(mail) -> str:
    try:
        sender = getattr(mail, "Sender", None)
        if sender and getattr(sender, "AddressEntryUserType", None) == 0:
            exchange_user = sender.GetExchangeUser()
            address = getattr(exchange_user, "PrimarySmtpAddress", "")
            if address:
                return str(address)
    except Exception:
        pass
    try:
        address = mail.PropertyAccessor.GetProperty(
            "http://schemas.microsoft.com/mapi/proptag/0x39FE001E"
        )
        if address:
            return str(address)
    except Exception:
        pass
    return str(
        getattr(mail, "SenderEmailAddress", "")
        or getattr(mail, "SenderName", "")
        or "Unbekannt"
    )


def _normalise_mailbox_name(value: object) -> str:
    return " ".join(str(value or "").casefold().split())


def _resolve_inbox(namespace, mailbox_name: str):
    """Findet ein Postfach über Root- oder Store-Anzeigename und liefert Inbox."""
    requested = _normalise_mailbox_name(mailbox_name)
    if not requested:
        raise OutlookUnavailableError("Der konfigurierte Outlook-Postfachname ist leer.")

    try:
        root = namespace.Folders.Item(mailbox_name)
        return root.Store.GetDefaultFolder(6)
    except Exception:
        pass

    available: list[str] = []
    for index in range(1, int(namespace.Folders.Count) + 1):
        try:
            root = namespace.Folders.Item(index)
            root_name = str(getattr(root, "Name", "") or "").strip()
            store = getattr(root, "Store", None)
            store_name = str(getattr(store, "DisplayName", "") or "").strip()
            labels = [label for label in (root_name, store_name) if label]
            available.extend(labels)
            normalised = [_normalise_mailbox_name(label) for label in labels]
            if requested in normalised or any(
                requested in label or label in requested for label in normalised
            ):
                return store.GetDefaultFolder(6)
        except Exception:
            continue

    names = ", ".join(dict.fromkeys(available)) or "keine lesbaren Postfächer"
    raise OutlookUnavailableError(
        f"Das konfigurierte Outlook-Postfach «{mailbox_name}» wurde nicht gefunden. "
        f"Verfügbar: {names}. Bei Bedarf MD_OUTLOOK_MAILBOX anpassen."
    )


def review_sandbox() -> bool:
    """Die Testumgebung (``HR_REVIEW_SANDBOX``) erstellt und sendet nie eine Nachricht.

    Letzte Sperre für jeden Versandweg; die Routen weisen den Versand schon vorher ab.
    """
    try:
        from flask import current_app, has_app_context
        return has_app_context() and bool(current_app.config.get("HR_REVIEW_SANDBOX"))
    except ImportError:
        return False


PRACTICE_STAND_IN_KEY = "OUTLOOK_STAND_IN"


def practice_mode() -> bool:
    """Der Übungsmodus (``HR_PRACTICE`` in der App-Konfiguration oder in der Umgebung) ist aktiv."""
    if os.environ.get("HR_PRACTICE", "").strip() not in ("", "0"):
        return True
    try:
        from flask import current_app, has_app_context
        return has_app_context() and bool(current_app.config.get("HR_PRACTICE"))
    except ImportError:
        return False


def practice_stand_in():
    """Im Übungsmodus der Outlook-Stellvertreter der App, sonst ``None``.

    Letzte Sperre: Im Übungsmodus erreicht kein Weg COM oder Outlook. Fehlt der
    Stellvertreter (``OUTLOOK_STAND_IN``), bricht jeder Zugriff mit einer Meldung ab.
    """
    if not practice_mode():
        return None
    stand_in = None
    try:
        from flask import current_app, has_app_context
        if has_app_context():
            stand_in = current_app.config.get(PRACTICE_STAND_IN_KEY)
    except ImportError:
        stand_in = None
    if stand_in is None:
        raise OutlookUnavailableError(
            "Übungsmodus: Outlook bleibt gesperrt, und es ist kein Übungs-Postausgang hinterlegt. "
            "Bitte die Übung über MD-Uebung.bat neu starten."
        )
    return stand_in


class OutlookDraftAdapter:
    """Erzeugt oder versendet S/MIME-markierte Outlook-Nachrichten."""

    def create_encrypted_draft(
        self,
        *,
        sender_email: str,
        recipient_email: str,
        subject: str,
        body_html: str,
        attachments: list[Path],
    ) -> DraftResult:
        return self._create_encrypted_message(
            sender_email=sender_email,
            recipient_email=recipient_email,
            subject=subject,
            body_html=body_html,
            attachments=attachments,
            send_now=False,
        )

    def send_encrypted(
        self,
        *,
        sender_email: str,
        recipient_email: str,
        subject: str,
        body_html: str,
        attachments: list[Path],
    ) -> DraftResult:
        return self._create_encrypted_message(
            sender_email=sender_email,
            recipient_email=recipient_email,
            subject=subject,
            body_html=body_html,
            attachments=attachments,
            send_now=True,
        )

    def _create_encrypted_message(
        self,
        *,
        sender_email: str,
        recipient_email: str,
        subject: str,
        body_html: str,
        attachments: list[Path],
        send_now: bool,
    ) -> DraftResult:
        if review_sandbox():
            raise OutlookUnavailableError("HR-Test: Outlook-Zugriff bleibt gesperrt.")
        stand_in = practice_stand_in()
        if stand_in is not None:
            method = stand_in.send_encrypted if send_now else stand_in.create_encrypted_draft
            return method(sender_email=sender_email, recipient_email=recipient_email, subject=subject,
                          body_html=body_html, attachments=attachments)
        try:
            import pythoncom
            import win32com.client as win32
        except ImportError as exc:
            raise OutlookUnavailableError(
                "Die Outlook-Integration benötigt Windows, klassisches Outlook und pywin32."
            ) from exc

        missing = [str(path) for path in attachments if not path.is_file()]
        if missing:
            raise FileNotFoundError("Anhang nicht gefunden: " + ", ".join(missing))

        pythoncom.CoInitialize()
        mail = None
        save_started = False
        send_started = False
        try:
            outlook = win32.Dispatch("Outlook.Application")
            mail = outlook.CreateItem(0)
            mail.SentOnBehalfOfName = sender_email
            mail.To = recipient_email
            mail.Subject = subject
            mail.HTMLBody = body_html
            for attachment in attachments:
                mail.Attachments.Add(str(attachment.resolve()))
            mail.PropertyAccessor.SetProperty(PR_SECURITY_FLAGS, SECFLAG_ENCRYPTED)
            save_started = True
            mail.Save()
            security_flags = int(
                mail.PropertyAccessor.GetProperty(PR_SECURITY_FLAGS) or 0
            )
            verified = bool(security_flags & SECFLAG_ENCRYPTED)
            if not verified:
                try:
                    mail.Delete()
                except Exception:
                    pass
                raise EncryptionVerificationError(
                    "Outlook hat den Entwurf nicht als S/MIME-verschlüsselt gespeichert."
                )
            entry_id = str(getattr(mail, "EntryID", "") or "")
            if send_now:
                send_started = True
                mail.Send()
            return DraftResult(entry_id=entry_id, encryption_flag_verified=True)
        except (EncryptionVerificationError, FileNotFoundError):
            raise
        except Exception as exc:
            removed = False
            if mail is not None:
                try:
                    mail.Delete()
                    removed = True
                except Exception:
                    pass
            action = "versendet" if send_now else "als Entwurf erstellt"
            error = OutlookUnavailableError(
                f"Die verschlüsselte Outlook-Nachricht konnte nicht {action} werden: {exc}"
            )
            # Nach der Übergabe zum Senden ist offen, ob die Nachricht hinausging; ein
            # gespeicherter Entwurf, der sich nicht entfernen liess, liegt noch in Outlook.
            error.outcome_uncertain = send_started or (save_started and not removed)
            raise error from exc
        finally:
            pythoncom.CoUninitialize()

class OutlookInboxAdapter:
    """Liest Nachrichten/Anhänge und verschiebt abschliessend verarbeitete Mails."""

    def __init__(self):
        self.read_errors: list[str] = []

    def read_messages(
        self, *, mailbox_name: str, limit: int = 1000
    ) -> list[InboundMessage]:
        self.read_errors = []
        stand_in = practice_stand_in()
        if stand_in is not None:
            messages = stand_in.read_messages(mailbox_name=mailbox_name, limit=limit)
            self.read_errors = list(getattr(stand_in, "read_errors", []))
            return messages
        try:
            import pythoncom
            import win32com.client as win32
        except ImportError as exc:
            raise OutlookUnavailableError(
                "Die Outlook-Integration benötigt Windows, klassisches Outlook und pywin32."
            ) from exc

        pythoncom.CoInitialize()
        try:
            namespace = win32.Dispatch("Outlook.Application").GetNamespace("MAPI")
            inbox = _resolve_inbox(namespace, mailbox_name)
            items = inbox.Items
            items.Sort("[ReceivedTime]", True)
            messages: list[InboundMessage] = []
            self.read_errors = []
            for position in range(1, min(int(items.Count), limit) + 1):
                mail = None
                try:
                    mail = items.Item(position)
                    if int(getattr(mail, "Class", 0) or 0) != 43:
                        continue
                    generated = False
                    for property_name in (PR_MD_FORWARD, PR_MD_FORWARD_HEADER):
                        try:
                            generated = generated or bool(mail.PropertyAccessor.GetProperty(property_name))
                        except Exception:
                            pass
                    if generated:
                        continue
                    attachments: list[InboundAttachment] = []
                    from webapp.services.mail_content import attachment_role
                    descriptors = []
                    for index in range(1, int(mail.Attachments.Count) + 1):
                        attachment = mail.Attachments.Item(index)
                        filename = str(getattr(attachment, 'FileName', '') or '').strip() or f'Anhang-{index}'
                        if not _embedded_image(attachment, filename):
                            descriptors.append((index, attachment, filename))
                    admitted = any(attachment_role(name) != 'other' for _, _, name in descriptors)
                    with TemporaryDirectory(prefix="md-mail-") as temporary:
                        temporary_dir = Path(temporary)
                        for index, attachment, filename in descriptors:
                            temporary_path = temporary_dir / f"attachment-{index}"
                            if admitted:
                                attachment.SaveAsFile(str(temporary_path))
                            attachments.append(
                                InboundAttachment(index, filename, temporary_path.read_bytes() if admitted else b'')
                            )
                    body_text, body_read_error = None, ''
                    if admitted:
                        try:
                            body_text = str(mail.Body or '')
                        except Exception:
                            body_read_error = 'Nachrichtentext nicht lesbar. Bitte das Original in Outlook öffnen.'
                    try:
                        internet_message_id = str(
                            mail.PropertyAccessor.GetProperty(
                                "http://schemas.microsoft.com/mapi/proptag/0x1035001E"
                            )
                            or ""
                        )
                    except Exception:
                        internet_message_id = ""
                    received_at = getattr(mail, "ReceivedTime", None)
                    if not isinstance(received_at, datetime):
                        received_at = datetime.now().astimezone()
                    messages.append(
                        InboundMessage(
                            entry_id=str(getattr(mail, "EntryID", "") or ""),
                            internet_message_id=internet_message_id,
                            sender_email=_sender_email(mail),
                            subject=str(getattr(mail, "Subject", "") or ""),
                            received_at=received_at,
                            attachments=tuple(attachments),
                            body_text=body_text,
                            body_read_error=body_read_error,
                        )
                    )
                except Exception as exc:
                    # Never return partial attachments: this mail must be retried
                    # after Outlook can decrypt/read it, without duplicate marks.
                    label = f"Nachricht an Position {position}"
                    if mail is not None:
                        try:
                            label = str(mail.Subject or label)
                        except Exception:
                            pass
                    detail = str(exc)
                    if any(value in detail.casefold() for value in
                           ("digitalen id", "digital id", "-2146893792", "80090020")):
                        detail = ("S/MIME-Nachricht konnte nicht entschlüsselt werden. "
                                  "Bitte diese Mail im klassischen Outlook unter demselben "
                                  "Windows-Benutzer öffnen und Zertifikat/privaten Schlüssel "
                                  "prüfen lassen. Anschliessend erneut scannen. " + detail)
                    self.read_errors.append(f"«{label}» wurde nicht verarbeitet und bleibt im Posteingang: {detail}")
            return messages
        except Exception as exc:
            raise OutlookUnavailableError(
                f"Das Outlook-Postfach konnte nicht gelesen werden: {exc}"
            ) from exc
        finally:
            pythoncom.CoUninitialize()

    def forward_for_processing(self, *, mailbox_name, entry_id, recipient_email,
                               subject, body_text, attachment_indices, attachment_manifest, token):
        """Forward selected original attachments; distinguish pre-Send failures."""
        if not recipient_email:
            raise ForwardNotSubmittedError('HR-Absenderadresse fehlt. Bitte unter «Einrichtung» eintragen.')
        try:
            stand_in = practice_stand_in()
        except OutlookUnavailableError as exc:
            raise ForwardNotSubmittedError(str(exc)) from exc
        if stand_in is not None:
            return stand_in.forward_for_processing(
                mailbox_name=mailbox_name, entry_id=entry_id, recipient_email=recipient_email,
                subject=subject, body_text=body_text, attachment_indices=attachment_indices,
                attachment_manifest=attachment_manifest, token=token)
        try:
            import pythoncom
            import win32com.client as win32
        except ImportError as exc:
            raise ForwardNotSubmittedError('Die Weiterleitung benötigt Windows, klassisches Outlook und pywin32.') from exc
        pythoncom.CoInitialize()
        notice = None
        sending = False
        try:
            namespace = win32.Dispatch('Outlook.Application').GetNamespace('MAPI')
            inbox = _resolve_inbox(namespace, mailbox_name)
            store_id = str(getattr(inbox.Store, 'StoreID', '') or '')
            original = namespace.GetItemFromID(entry_id, store_id)
            import hashlib
            with TemporaryDirectory(prefix='md-forward-check-') as directory:
                for expected in attachment_manifest:
                    attachment = original.Attachments.Item(expected['index'])
                    if str(attachment.FileName) != expected['name']:
                        raise ValueError('Anhangnamen im Original haben sich geändert. Weitergabe zuerst in Outlook prüfen.')
                    path = Path(directory) / str(expected['index'])
                    attachment.SaveAsFile(str(path))
                    if hashlib.sha256(path.read_bytes()).hexdigest() != expected['sha256']:
                        raise ValueError('Ein Anhang im Original hat sich geändert. Weitergabe zuerst in Outlook prüfen.')
            notice = original.Forward()
            # Forward retains original order, including inline attachments.
            if int(notice.Attachments.Count) != int(original.Attachments.Count):
                raise ValueError('Outlook hat die Anhangliste beim Weiterleiten verändert. Original manuell prüfen.')
            selected = set(attachment_indices)
            if not selected or not selected <= set(range(1, int(original.Attachments.Count) + 1)):
                raise ValueError('Die ausgewählten Anhänge sind im Original nicht mehr vorhanden.')
            for index in range(int(notice.Attachments.Count), 0, -1):
                if index not in selected:
                    notice.Attachments.Remove(index)
            notice.To = recipient_email
            notice.CC = ''
            notice.BCC = ''
            notice.Subject = subject
            notice.Body = body_text
            notice.PropertyAccessor.SetProperty(PR_MD_FORWARD, token)
            notice.PropertyAccessor.SetProperty(PR_MD_FORWARD_HEADER, token)
            notice.PropertyAccessor.SetProperty(PR_SECURITY_FLAGS, SECFLAG_ENCRYPTED)
            notice.Save()
            if not int(notice.PropertyAccessor.GetProperty(PR_SECURITY_FLAGS) or 0) & SECFLAG_ENCRYPTED:
                raise EncryptionVerificationError('Die Hinweismail konnte nicht als S/MIME-verschlüsselt vorbereitet werden.')
            notice_id = str(getattr(notice, 'EntryID', '') or '')
            sending = True
            notice.Send()
            return notice_id
        except Exception as exc:
            if sending:
                raise ForwardOutcomeUnknownError(str(exc)) from exc
            if notice is not None:
                try:
                    notice.Delete()
                except Exception:
                    pass
            raise ForwardNotSubmittedError(str(exc)) from exc
        finally:
            pythoncom.CoUninitialize()

    def move_message(
        self, *, mailbox_name: str, entry_id: str, target_folder: str
    ) -> str:
        stand_in = practice_stand_in()
        if stand_in is not None:
            return stand_in.move_message(mailbox_name=mailbox_name, entry_id=entry_id, target_folder=target_folder)
        try:
            import pythoncom
            import win32com.client as win32
        except ImportError as exc:
            raise OutlookUnavailableError(
                "Die Outlook-Integration benötigt Windows, klassisches Outlook und pywin32."
            ) from exc

        pythoncom.CoInitialize()
        try:
            namespace = win32.Dispatch("Outlook.Application").GetNamespace("MAPI")
            inbox = _resolve_inbox(namespace, mailbox_name)
            try:
                destination = inbox.Folders.Item(target_folder)
            except Exception:
                destination = inbox.Parent.Folders.Item(target_folder)
            store_id = str(getattr(inbox.Store, "StoreID", "") or "")
            message = namespace.GetItemFromID(entry_id, store_id)
            moved = message.Move(destination)
            return str(getattr(moved, "EntryID", "") or entry_id)
        except Exception as exc:
            raise OutlookUnavailableError(
                f"Die Outlook-Nachricht konnte nicht nach «{target_folder}» verschoben werden: {exc}"
            ) from exc
        finally:
            pythoncom.CoUninitialize()
