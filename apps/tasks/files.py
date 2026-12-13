"""Files on tasks. They are kept in the media folder, as voice notes are, and
are served only through the task (apps.tasks.views), to who can see it."""
import uuid

from django.core.files.storage import default_storage
from django.db import transaction
from django.http import FileResponse

MAX_FILE = 15 * 1024 * 1024
ALLOWED_FILES = {
    'image/jpeg', 'image/png', 'image/gif', 'image/webp', 'application/pdf', 'text/csv', 'text/plain',
    'application/msword', 'application/vnd.ms-excel', 'application/vnd.ms-powerpoint',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    'application/zip',
}
# Opened in the browser. Every other kind is always downloaded.
INLINE = {'image/jpeg', 'image/png', 'image/gif', 'image/webp', 'application/pdf', 'text/plain'}


def new_key(task_id, name):
    ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    ext = ''.join(c for c in ext if c.isalnum())[:10]
    return f'tasks/{task_id}/{uuid.uuid4().hex}{f".{ext}" if ext else ""}'


def save(file, task_id):
    """Write the upload to the media folder and return its key."""
    return default_storage.save(new_key(task_id, file.name), file)


def remove(key):
    if key and default_storage.exists(key):
        default_storage.delete(key)


def remove_after_commit(key):
    transaction.on_commit(lambda: remove(key))


def response(attachment, *, download=False):
    """The file for the browser. Raises FileNotFoundError when it's gone.

    The type is the one the uploader's browser gave, so the browser is told
    not to guess another, and only images, PDF and plain text open in a tab.
    """
    inline = not download and attachment.content_type in INLINE
    handle = default_storage.open(attachment.file, 'rb')
    reply = FileResponse(
        handle, as_attachment=not inline, filename=attachment.name,
        content_type=attachment.content_type if inline else 'application/octet-stream',
    )
    reply['X-Content-Type-Options'] = 'nosniff'
    reply['Cache-Control'] = 'private, no-store'
    if attachment.content_type != 'application/pdf':
        reply['Content-Security-Policy'] = 'sandbox'
    return reply
