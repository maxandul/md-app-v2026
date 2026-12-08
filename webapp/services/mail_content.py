"""Filename admission and conservative, display-only mail text preparation."""
import re
import unicodedata


def attachment_role(filename):
    folded = unicodedata.normalize('NFKC', filename).casefold().replace('ü', 'ue')
    compact = re.sub(r'[\W_]+', '', folded)
    if 'probezeit' in compact:
        return 'probation'
    if any(word in compact for word in ('rueckblick', 'ausblick', 'feedback')):
        return 'regular'
    return 'other'


def preview_text(body):
    """Only strip standalone greetings/signoffs separated by a blank line.

    Ambiguous passages and quoted messages remain visible. This text never
    drives a case decision, a deadline or a reminder.
    """
    lines = body.replace('\r\n', '\n').replace('\r', '\n').strip().split('\n')
    if len(lines) > 2 and not lines[1].strip() and re.fullmatch(
        r'(?:hallo|guten tag|liebe[rs]?|sehr geehrte[rs]?)[^.!?]{0,90}[,!]?',
        lines[0].strip(), re.IGNORECASE,
    ):
        lines = lines[2:]
    for index, line in enumerate(lines):
        if index and not lines[index - 1].strip() and re.fullmatch(
            r'(?:freundliche gr(?:ü|ue)sse|mit freundlichen gr(?:ü|ue)ssen|beste gr(?:ü|ue)sse|kind regards|best regards)[,!]?',
            line.strip(), re.IGNORECASE,
        ):
            # A short personal signature only. Do not hide a quoted thread or
            # a new paragraph that may carry an additional request.
            tail = lines[index + 1:]
            signature_line = r'(?:[A-ZÄÖÜ][a-zäöüéèáàß]+(?:[- ][A-ZÄÖÜ][a-zäöüéèáàß]+){0,4}|[^\s@]+@[^\s@]+|(?:Tel\.?\s*)?\+?[\d ()/-]{6,30})'
            if len(tail) <= 4 and all(re.fullmatch(signature_line, t.strip()) for t in tail):
                lines = lines[:index]
            break
    return '\n'.join(lines).strip()
