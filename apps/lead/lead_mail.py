"""Emails a counselor writes to a lead, from a saved template or from scratch.

The subject and body hold variables written {{key}} ({{first_name}},
{{course}}, {{my_phone}}...). They are filled with the lead's own details when
the email is previewed or sent. The body comes from the web app's editor as
HTML; clean_html() keeps only simple formatting (paragraphs, bold, lists,
links...) and the email adds the website's design around it
(lead/emails/composed.html). Replies go to the counselor who sent it.

Each email is kept in EmailLog (kind lead_email) and shows on the lead's
History tab.
"""
import re
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
from typing import Callable

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.global_config.mailer import html_to_text, queue_email, render_email
from apps.global_config.models import EmailLog
from apps.lead.emails import NEPAL, day, npr, phone_text

TEMPLATE = 'lead/emails/composed.html'
BULK_LIMIT = 200

# Variables -------------------------------------------------------------------


def _name(lead):
    return (lead.full_name or lead.username or '').strip()


def _course(lead):
    """The course the lead is about: the main course, else the newest enquiry's."""
    if lead.primary_course_id:
        return lead.primary_course
    enquiry = lead.course_interests.filter(course__isnull=False).select_related('course').order_by(
        '-created_at', '-id',
    ).first()
    return enquiry.course if enquiry else None


def _course_name(lead):
    course = _course(lead)
    if course:
        return course.name
    enquiry = lead.course_interests.order_by('-created_at', '-id').first()
    return enquiry.label if enquiry else ''


def _course_fee(lead):
    course = _course(lead)
    return npr(course.full_amount) if course and course.full_amount else ''


def _next_batch(lead):
    """The start day of the course's next batch that has not started yet."""
    from apps.course.models import CourseBatch

    course = _course(lead)
    if not course:
        return ''
    batch = CourseBatch.objects.filter(
        course=course, is_active=True, start_date__gte=timezone.localdate(),
    ).exclude(status=CourseBatch.Status.CLOSED).order_by('start_date').first()
    return day(batch.start_date) if batch else ''


def _counselor(lead):
    return lead.assigned_counselor


@dataclass(frozen=True)
class Variable:
    key: str
    label: str
    group: str
    sample: str
    value: Callable


VARIABLES = [
    Variable('first_name', 'First name', 'Lead', 'Sita', lambda lead, me: _name(lead).split(' ')[0]),
    Variable('name', 'Full name', 'Lead', 'Sita Sharma', lambda lead, me: _name(lead)),
    Variable('phone', 'Phone', 'Lead', '986-0534340', lambda lead, me: phone_text(lead.phone)),
    Variable('email', 'Email', 'Lead', 'sita@example.com', lambda lead, me: lead.email or ''),
    Variable('course', 'Course', 'Lead', 'Data Science', lambda lead, me: _course_name(lead)),
    Variable('course_fee', 'Course fee', 'Lead', 'NPR 25,000', lambda lead, me: _course_fee(lead)),
    Variable('next_batch', 'Next batch starts', 'Lead', '15 Jan 2027', lambda lead, me: _next_batch(lead)),
    Variable('branch', 'Branch', 'Lead', 'Sankhamul', lambda lead, me: lead.branch.name if lead.branch_id else ''),
    Variable(
        'counselor', 'Counselor', 'Counselor', 'Ram Thapa',
        lambda lead, me: _counselor(lead).name if _counselor(lead) else '',
    ),
    Variable(
        'counselor_phone', 'Counselor phone', 'Counselor', '980-1234567',
        lambda lead, me: phone_text(_counselor(lead).phone) if _counselor(lead) else '',
    ),
    Variable(
        'counselor_email', 'Counselor email', 'Counselor', 'ram@skillshikshya.com',
        lambda lead, me: _counselor(lead).email if _counselor(lead) else '',
    ),
    Variable('my_name', 'My name', 'Me', 'Ram Thapa', lambda lead, me: me.name if me else ''),
    Variable('my_phone', 'My phone', 'Me', '980-1234567', lambda lead, me: phone_text(me.phone) if me else ''),
    Variable('my_email', 'My email', 'Me', 'ram@skillshikshya.com', lambda lead, me: me.email if me else ''),
    Variable(
        'today', 'Today', 'Other', '7 Dec 2026',
        lambda lead, me: day(timezone.now().astimezone(NEPAL).date()),
    ),
]
BY_KEY = {v.key: v for v in VARIABLES}

TOKEN = re.compile(r'\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}')


def variables_list():
    return [{'key': v.key, 'label': v.label, 'group': v.group, 'sample': v.sample} for v in VARIABLES]


def used_keys(*texts):
    """The variable keys in these texts, in order, each once."""
    seen = {}
    for text in texts:
        for key in TOKEN.findall(text or ''):
            seen.setdefault(key, None)
    return list(seen)


def unknown_keys(*texts):
    return [key for key in used_keys(*texts) if key not in BY_KEY]


def values_for(lead, me, keys=None):
    """{key: value} for this lead and sender; only `keys` when given."""
    wanted = BY_KEY if keys is None else [k for k in keys if k in BY_KEY]
    return {key: (BY_KEY[key].value(lead, me) or '').strip() for key in wanted}


def sample_values(me):
    """Example values for a preview with no lead; "me" is the real sender."""
    values = {v.key: v.sample for v in VARIABLES}
    if me:
        values.update(values_for(None, me, ['my_name', 'my_phone', 'my_email']))
    values['today'] = BY_KEY['today'].value(None, me)
    return values


_BLANK = '\x00'  # where a blank value went, until the spaces around it are tidied
_EMPTY_INLINE = re.compile(r'<(strong|em|u|s)>\x00</\1>')
_SPACE_BEFORE_BLANK = re.compile(r'[ \xa0]*\x00(?=[,.!?;:)]|<|$)')


def fill(text, values, *, html):
    """Put the values in place of {{key}}. A blank value also drops the space
    before it when punctuation follows ("Hi {{first_name}}," -> "Hi,")."""

    def value(match):
        key = match.group(1)
        if key not in values:
            return match.group(0)
        if not values[key]:
            return _BLANK
        return escape(values[key]) if html else values[key]

    out = TOKEN.sub(value, (text or '').replace(_BLANK, ''))
    if _BLANK in out:
        for _ in range(3):  # bold inside italic...
            out = _EMPTY_INLINE.sub(_BLANK, out)
        out = _SPACE_BEFORE_BLANK.sub('', out).replace(_BLANK, '')
    return out


# HTML from the editor -----------------------------------------------------------

FONT = "font-family: 'Outfit', Arial, sans-serif;"
TEXT = f'font-size: 14px; color: #4b5563; line-height: 1.6; {FONT}'
STYLES = {
    'p': f'{TEXT} margin: 0 0 12px 0;',
    'h2': f'font-size: 20px; color: #111827; font-weight: 700; line-height: 1.3; margin: 20px 0 8px 0; {FONT}',
    'h3': f'font-size: 16px; color: #111827; font-weight: 700; line-height: 1.4; margin: 16px 0 8px 0; {FONT}',
    'ul': f'{TEXT} margin: 0 0 12px 0; padding-left: 22px;',
    'ol': f'{TEXT} margin: 0 0 12px 0; padding-left: 22px;',
    'li': f'{TEXT} margin: 0 0 4px 0;',
    'blockquote': f'{TEXT} margin: 0 0 12px 0; padding: 4px 0 4px 14px; border-left: 3px solid #1da077;',
    'a': 'color: #10b981; text-decoration: underline;',
    'hr': 'border: 0; border-top: 1px solid #ededed; margin: 16px 0;',
}
# Tags kept as they are; others are dropped but their text is kept.
BLOCK = {'p', 'h2', 'h3', 'ul', 'ol', 'li', 'blockquote'}
INLINE = {'strong', 'em', 'u', 's', 'a'}
EMPTY = {'br', 'hr'}
RENAME = {'b': 'strong', 'i': 'em', 'strike': 's', 'del': 's', 'h1': 'h2', 'h4': 'h3', 'h5': 'h3', 'h6': 'h3'}
DROP_WITH_CONTENT = {'script', 'style', 'head', 'title', 'iframe', 'object', 'template', 'noscript'}
SAFE_LINK = re.compile(r'^(https?://|mailto:|tel:|\{\{)', re.I)
MAX_BODY = 100_000


class _Cleaner(HTMLParser):
    def __init__(self, styled):
        super().__init__(convert_charrefs=True)
        self.styled = styled
        self.out = []
        self.open = []  # tags written, to close in order
        self.skip = 0
        self.block_text = []  # per open block: had text?

    def _start(self, tag, attrs=''):
        style = f' style="{STYLES[tag]}"' if self.styled and tag in STYLES else ''
        self.out.append(f'<{tag}{attrs}{style}>')

    def handle_starttag(self, tag, attrs):
        tag = RENAME.get(tag, tag)
        if tag in DROP_WITH_CONTENT:
            self.skip += 1
            return
        if self.skip:
            return
        if tag in EMPTY:
            self._start(tag)
            return
        if tag not in BLOCK and tag not in INLINE:
            return
        attrs_text = ''
        if tag == 'a':
            href = (dict(attrs).get('href') or '').strip()
            if not SAFE_LINK.match(href):
                return
            attrs_text = f' href="{escape(href, quote=True)}"'
            if self.styled and href.lower().startswith('http'):
                attrs_text += ' target="_blank" rel="noopener"'
        self._start(tag, attrs_text)
        self.open.append(tag)
        if tag in BLOCK:
            self.block_text.append(False)

    def handle_startendtag(self, tag, attrs):
        tag = RENAME.get(tag, tag)
        if not self.skip and tag in EMPTY:
            self._start(tag)

    def handle_endtag(self, tag):
        tag = RENAME.get(tag, tag)
        if tag in DROP_WITH_CONTENT:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag not in self.open:
            return
        while self.open:
            top = self.open.pop()
            if top in BLOCK:
                had_text = self.block_text.pop()
                # An empty line in the editor keeps its height in the email.
                if self.styled and top == 'p' and not had_text and not self.out[-1].startswith('<br'):
                    self.out.append('<br>')
            self.out.append(f'</{top}>')
            if top == tag:
                break

    def handle_data(self, data):
        if self.skip:
            return
        if data.strip() and self.block_text:
            self.block_text[-1] = True
        self.out.append(escape(data, quote=False))

    def result(self):
        while self.open:
            self.handle_endtag(self.open[-1])
        return ''.join(self.out).strip()


def clean_html(html, *, styled=False):
    """Only simple formatting kept: p, h2, h3, lists, quotes, bold, italic,
    underline, strike, links (http, mailto, tel), br, hr. `styled` adds the
    inline styles email apps need."""
    cleaner = _Cleaner(styled)
    cleaner.feed(html or '')
    cleaner.close()
    return cleaner.result()


def is_blank(html):
    return not re.sub(r'<[^>]+>|&nbsp;|\s', '', html or '')


# Compose, preview, send -----------------------------------------------------------


@dataclass
class Composed:
    subject: str
    html: str
    text: str
    missing: list
    unknown: list


def compose(subject, body, values):
    """The finished email for these values. `missing` are the variables used
    that have no value (left blank); `unknown` are {{keys}} that are no variable."""
    keys = used_keys(subject, body)
    missing = [{'key': k, 'label': BY_KEY[k].label} for k in keys if k in BY_KEY and not values.get(k)]
    unknown = [k for k in keys if k not in BY_KEY]
    filled_subject = ' '.join(fill(subject, values, html=False).split())
    filled_body = fill(clean_html(body), values, html=True)
    styled = clean_html(filled_body, styled=True)
    preheader = ' '.join(html_to_text(styled).split())[:140]
    html, text = render_email(TEMPLATE, {'subject': filled_subject, 'body': styled, 'preheader': preheader})
    return Composed(filled_subject, html, text, missing, unknown)


def preview(subject, body, *, lead=None, me=None):
    """(the email, every variable's value): the lead's own, else example values."""
    values = values_for(lead, me) if lead else sample_values(me)
    return compose(subject, body, values), values


def _count_use(template):
    if template is None:
        return
    type(template).objects.filter(pk=template.pk).update(
        use_count=F('use_count') + 1, last_used_at=timezone.now(),
    )


def _queue(lead, me, subject, body, to):
    composed = compose(subject, body, values_for(lead, me, used_keys(subject, body)))
    log = EmailLog.objects.create(
        kind=EmailLog.Kind.LEAD_EMAIL, to_email=to, subject=composed.subject[:255],
        body_html=composed.html, body_text=composed.text, reply_to=(me.email if me else '') or '',
        lead=lead, created_by=me,
    )
    from apps.global_config.tasks import send_email_task

    log_id = log.id
    transaction.on_commit(lambda: send_email_task.delay(log_id))
    return log


def _contact_emails(lead):
    return {c.email.lower() for c in lead.contacts.all() if c.email}


def bulk_address(lead):
    """Where a bulk email to the lead goes: its own email, else the first of its
    contact people (B2B) with an email who may be emailed. Blank when none."""
    if lead.email:
        return lead.email
    for contact in lead.contacts.all():
        if contact.email and not contact.no_email:
            return contact.email
    return ''


@transaction.atomic
def send_to_lead(lead, me, *, subject, body, template=None, to=None):
    """Queue the email to the lead. An address typed in is saved on a lead that
    has none, unless it is one of the lead's contact people's."""
    to = (to or lead.email or '').strip()
    if to and not lead.email and to.lower() not in _contact_emails(lead):
        lead.email = to
        lead.updated_by = me
        lead._changed_by = me
        lead.save(update_fields=['email', 'updated_by', 'updated_at'])
    log = _queue(lead, me, subject, body, to)
    _count_use(template)
    return log


def check_bulk(leads, me, *, subject, body):
    """What sending to these leads would do: how many go, who has no email,
    and how many leads lack each variable used."""
    keys = [k for k in used_keys(subject, body) if k in BY_KEY]
    no_email, missing = [], {}
    sending = 0
    for lead in leads:
        if not bulk_address(lead):
            no_email.append({'id': lead.id, 'name': lead.display_name})
            continue
        sending += 1
        values = values_for(lead, me, keys)
        for key in keys:
            if not values.get(key):
                missing[key] = missing.get(key, 0) + 1
    return {
        'sending': sending,
        'no_email': no_email,
        'missing': [{'key': k, 'label': BY_KEY[k].label, 'leads': n} for k, n in missing.items()],
    }


@transaction.atomic
def send_to_leads(leads, me, *, subject, body, template=None):
    """Queue one email per lead with an address (bulk_address); the others are listed as skipped."""
    sent, skipped = 0, []
    for lead in leads:
        to = bulk_address(lead)
        if not to:
            skipped.append({'id': lead.id, 'name': lead.display_name, 'reason': 'No email address'})
            continue
        _queue(lead, me, subject, body, to)
        sent += 1
    if sent:
        _count_use(template)
    return {'sent': sent, 'skipped': skipped}
