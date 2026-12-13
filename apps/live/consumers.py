"""The browsers' live connection: /ws/live/?ws=<workspace slug>.

Signs in with the same access_token cookie as the API and joins the groups of
the workspace the app has open. Passes on what changed (apps.live.events) and
who has which lead open right now ("presence").

Presence is kept in this process's memory: the realtime service runs as one
process. When it restarts, every browser connects again and says once more
which lead it has open.
"""
import logging
import time

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.http.cookie import parse_cookie
from urllib.parse import parse_qs

from apps.live.events import ALL_GROUP, user_all_group, user_group, workspace_group

log = logging.getLogger(__name__)

# Not signed in, or the sign-in ran out: the app refreshes it and connects again.
CLOSE_SIGNED_OUT = 4001
# The workspace asked for is not one this person may open.
CLOSE_NO_WORKSPACE = 4003

STATES = ('viewing', 'editing')

# Join the groups again now and then: Redis forgets group members after a day.
REJOIN_SECONDS = 3600

# workspace id -> {channel name: {'lead', 'user', 'name', 'state'}}
_presence = {}


def _people(workspace_id):
    return sorted(
        _presence.get(workspace_id, {}).values(),
        key=lambda p: (p['lead'], p['name'].lower(), p['user']),
    )


def sign_in(raw_token, slug):
    """(user, token expiry, workspace id) for the cookie and slug, else None."""
    from rest_framework_simplejwt.authentication import JWTAuthentication
    from rest_framework_simplejwt.exceptions import AuthenticationFailed, InvalidToken

    from apps.workspace.access import open_workspace_ids
    from apps.workspace.context import default_workspace_id
    from apps.workspace.models import Workspace

    auth = JWTAuthentication()
    try:
        token = auth.get_validated_token(raw_token)
        user = auth.get_user(token)
    except (InvalidToken, AuthenticationFailed):
        return None
    if not user.is_active:
        return None
    allowed = open_workspace_ids(user)
    workspace_id = None
    if slug:
        workspace_id = Workspace.objects.filter(slug=slug).values_list('id', flat=True).first()
        if workspace_id not in allowed:
            return (user, int(token['exp']), None)
    else:
        workspace_id = default_workspace_id()
        if workspace_id not in allowed:
            workspace_id = allowed[0] if allowed else None
    return (user, int(token['exp']), workspace_id)


class LiveConsumer(AsyncJsonWebsocketConsumer):
    user = None
    workspace_id = None
    expires_at = 0
    joined_at = 0
    groups_in = ()

    async def connect(self):
        cookies = parse_cookie(dict(self.scope.get('headers') or []).get(b'cookie', b'').decode('latin-1'))
        raw = cookies.get('access_token')
        slug = (parse_qs(self.scope.get('query_string', b'').decode()).get('ws') or [''])[0].strip()
        found = await database_sync_to_async(sign_in)(raw, slug) if raw else None
        if found is None:
            await self.close(code=CLOSE_SIGNED_OUT)
            return
        self.user, self.expires_at, self.workspace_id = found
        if self.workspace_id is None:
            await self.close(code=CLOSE_NO_WORKSPACE)
            return
        self.groups_in = (
            workspace_group(self.workspace_id),
            user_group(self.user.pk, self.workspace_id),
            user_all_group(self.user.pk),
            ALL_GROUP,
        )
        await self._join()
        await self.accept()
        await self.send_json({'t': 'hello', 'me': self.user.pk})
        await self.send_json({'t': 'presence', 'people': _people(self.workspace_id)})

    async def _join(self):
        for group in self.groups_in:
            await self.channel_layer.group_add(group, self.channel_name)
        self.joined_at = time.monotonic()

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Also when the connection ended with an error: it leaves the lead.
            await self._leave()

    async def disconnect(self, code):
        await self._leave()

    async def _leave(self):
        """Leave the groups and the lead. Safe to call more than once."""
        groups, self.groups_in = self.groups_in, ()
        try:
            for group in groups:
                await self.channel_layer.group_discard(group, self.channel_name)
            if self.workspace_id is not None:
                left = _presence.get(self.workspace_id, {}).pop(self.channel_name, None)
                if left is not None:
                    await self._share_presence()
        except Exception:  # noqa: BLE001 - Redis down: groups expire, the others update on the next change
            log.warning('Leaving the live groups failed', exc_info=True)

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            return
        if time.time() >= self.expires_at:
            await self.close(code=CLOSE_SIGNED_OUT)
            return
        kind = content.get('t')
        if kind == 'ping':
            if time.monotonic() - self.joined_at > REJOIN_SECONDS:
                await self._join()
            await self.send_json({'t': 'pong'})
        elif kind == 'presence':
            await self._set_presence(content.get('lead'), content.get('state'))

    async def _set_presence(self, lead, state):
        here = _presence.setdefault(self.workspace_id, {})
        before = here.get(self.channel_name)
        if isinstance(lead, int) and not isinstance(lead, bool) and lead > 0 and state in STATES:
            now = {
                'lead': lead,
                'user': self.user.pk,
                'name': (self.user.name or '').strip() or 'Someone',
                'state': state,
            }
            here[self.channel_name] = now
        else:
            now = None
            here.pop(self.channel_name, None)
        if now != before:
            await self._share_presence()

    async def _share_presence(self):
        await self.channel_layer.group_send(
            workspace_group(self.workspace_id),
            {'type': 'live.presence', 'data': {'t': 'presence', 'people': _people(self.workspace_id)}},
        )

    # Group messages

    async def live_changes(self, event):
        await self.send_json(event['data'])

    async def live_notify(self, event):
        await self.send_json(event['data'])

    async def live_presence(self, event):
        await self.send_json(event['data'])
