"""Tell open browsers what changed, so their pages update without a reload.

Every process that saves records (the API, Celery) sends here; the realtime
service (apps.live.consumers) passes the messages on to the browsers of the
workspace. A message names what changed (a lead, a payment...), never what it
says: each browser fetches what it shows again, with its own rights.

An API request collects its changes and sends them once, after the response
(LiveMiddleware). Changes rolled back are never sent. Sending never breaks a
save: if Redis is down the change is simply not announced.
"""
import contextvars
import logging
import re

from django.db import transaction

log = logging.getLogger(__name__)

#: More changes than this in one request: the browsers refresh by kind instead.
MAX_ITEMS = 40

ALL_GROUP = 'live.all'


def workspace_group(workspace_id):
    return f'live.ws.{workspace_id}'


def user_group(user_id, workspace_id):
    return f'live.user.{user_id}.ws.{workspace_id}'


def user_all_group(user_id):
    """One person's browsers in every workspace."""
    return f'live.user.{user_id}'


class _Batch:
    def __init__(self, tab):
        self.tab = tab
        self.by = None
        # workspace id (None = every workspace) -> {(kind, id, action): item}
        self.items = {}


_batch = contextvars.ContextVar('live_batch', default=None)

_TAB = re.compile(r'^[A-Za-z0-9_-]{1,40}$')


def start_batch(tab=None):
    """Collect this request's changes. `tab` is the browser tab that asked (X-Live-Tab)."""
    return _batch.set(_Batch(tab if tab and _TAB.match(tab) else None))


def set_actor(user):
    """Who makes this request's changes, shown to the others as "by"."""
    batch = _batch.get()
    if batch is not None:
        batch.by = user


def _actor_payload(user):
    if user is None:
        return None
    return {'id': user.pk, 'name': (getattr(user, 'name', '') or '').strip()}


def flush_batch(token):
    batch = _batch.get()
    try:
        _batch.reset(token)
    except ValueError:  # Ended in another context (a Celery task's end).
        _batch.set(None)
    if batch is None or not batch.items:
        return
    by = _actor_payload(batch.by)
    for workspace_id, found in batch.items.items():
        items = list(found.values())
        data = {'t': 'changes', 'by': by, 'tab': batch.tab}
        if len(items) > MAX_ITEMS:
            data.update(items=[], kinds=sorted({i['kind'] for i in items}))
        else:
            data['items'] = items
        _group_send(workspace_group(workspace_id) if workspace_id else ALL_GROUP, 'live.changes', data)


def note_change(kind, obj_id, *, lead_id=None, action='updated', workspace_id=None):
    """Announce a change once the transaction it is in has committed."""
    item = {'kind': kind, 'id': obj_id, 'lead': lead_id, 'action': action}

    def add():
        batch = _batch.get()
        if batch is not None:
            batch.items.setdefault(workspace_id, {})[(kind, obj_id, action)] = item
            return
        # A job or the shell: send now.
        data = {'t': 'changes', 'by': None, 'tab': None, 'items': [item]}
        _group_send(workspace_group(workspace_id) if workspace_id else ALL_GROUP, 'live.changes', data)

    transaction.on_commit(add)


def notify_user(user_id, workspace_id, data):
    """Send one person's browsers in that workspace a message (a new notification).

    With no workspace it goes to their browsers in every workspace.
    """
    group = user_group(user_id, workspace_id) if workspace_id else user_all_group(user_id)
    transaction.on_commit(lambda: _group_send(group, 'live.notify', data))


def _group_send(group, kind, data):
    try:
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer

        layer = get_channel_layer()
        if layer is not None:
            async_to_sync(layer.group_send)(group, {'type': kind, 'data': data})
    except Exception:  # noqa: BLE001 - never let an announcement break a save
        log.warning('Live update not sent to %s', group, exc_info=True)
