import logging
from uuid import uuid4

import requests
from django.conf import settings

from accounts.features import training_write_blocked


logger = logging.getLogger(__name__)

TABLE = 'service_requests'
ATTACHMENTS_TABLE = 'service_request_attachments'
MESSAGES_TABLE = 'service_request_messages'
STATUS_HISTORY_TABLE = 'service_request_status_history'
BUCKET = 'service-request-attachments'
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
ALLOWED_ATTACHMENT_TYPES = {
    'image/jpeg', 'image/png', 'image/webp', 'application/pdf',
}


def _supabase_config():
    url = getattr(settings, 'SUPABASE_URL', '').rstrip('/')
    key = getattr(settings, 'SUPABASE_SERVICE_ROLE_KEY', '')
    if not url or not key:
        return None
    headers = {'apikey': key, 'Accept': 'application/json'}
    if not key.startswith('sb_secret_'):
        headers['Authorization'] = f'Bearer {key}'
    return f'{url}/rest/v1', url, headers


def fetch_service_requests_for_ward(ward):
    config = _supabase_config()
    if config is None:
        return None
    rest_url, _, headers = config
    try:
        response = requests.get(
            f'{rest_url}/{TABLE}',
            headers={**headers, 'Prefer': 'count=exact'},
            params={
                'ward_number': f'eq.{ward}',
                'select': '*',
                'order': 'created_at.desc',
            },
            timeout=15,
        )
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.error('Supabase service-request list failed: %s', exc)
        return None


def fetch_service_request(request_id, ward):
    config = _supabase_config()
    if config is None:
        return None, 'gateway_unconfigured'
    rest_url, _, headers = config
    try:
        response = requests.get(
            f'{rest_url}/{TABLE}',
            headers=headers,
            params={
                'id': f'eq.{request_id}',
                'ward_number': f'eq.{ward}',
                'select': '*',
                'limit': '1',
            },
            timeout=15,
        )
        response.raise_for_status()
        rows = response.json()
        if not rows:
            return None, 'not_found'
        return rows[0], None
    except (requests.RequestException, ValueError) as exc:
        logger.error('Supabase service-request lookup failed: %s', exc)
        return None, 'unreachable'


def fetch_service_request_thread(request_id, ward):
    request_row, error = fetch_service_request(request_id, ward)
    if error:
        return None, error
    config = _supabase_config()
    rest_url, _, headers = config
    try:
        messages = requests.get(
            f'{rest_url}/{MESSAGES_TABLE}',
            headers=headers,
            params={
                'service_request_id': f'eq.{request_id}',
                'select': '*',
                'order': 'created_at.asc',
            },
            timeout=15,
        )
        messages.raise_for_status()
        history = requests.get(
            f'{rest_url}/{STATUS_HISTORY_TABLE}',
            headers=headers,
            params={
                'service_request_id': f'eq.{request_id}',
                'select': '*',
                'order': 'created_at.asc',
            },
            timeout=15,
        )
        history.raise_for_status()
        attachments = requests.get(
            f'{rest_url}/{ATTACHMENTS_TABLE}',
            headers=headers,
            params={
                'service_request_id': f'eq.{request_id}',
                'select': '*',
                'order': 'created_at.asc',
            },
            timeout=15,
        )
        attachments.raise_for_status()
        return {
            'request': request_row,
            'messages': messages.json(),
            'status_history': history.json(),
            'attachments': attachments.json(),
        }, None
    except (requests.RequestException, ValueError) as exc:
        logger.error('Supabase service-request thread failed: %s', exc)
        return None, 'unreachable'


def create_service_request(fields):
    blocked = training_write_blocked()
    if blocked:
        return None, blocked
    config = _supabase_config()
    if config is None:
        return None, 'gateway_unconfigured'
    rest_url, _, headers = config
    try:
        response = requests.post(
            f'{rest_url}/{TABLE}',
            headers={**headers, 'Prefer': 'return=representation'},
            json=fields,
            timeout=15,
        )
        response.raise_for_status()
        rows = response.json()
        if not rows:
            return None, 'unreachable'
        return rows[0], None
    except (requests.RequestException, ValueError) as exc:
        logger.error('Supabase service-request insert failed: %s', exc)
        return None, 'unreachable'


def create_status_history(
    request_id,
    status,
    changed_by_name,
    user_id,
    note='',
):
    config = _supabase_config()
    rest_url, _, headers = config
    response = requests.post(
        f'{rest_url}/{STATUS_HISTORY_TABLE}',
        headers={**headers, 'Prefer': 'return=representation'},
        json={
            'service_request_id': request_id,
            'to_status': status,
            'changed_by_portal_user_id': user_id,
            'changed_by_name': changed_by_name,
            'note': note,
        },
        timeout=15,
    )
    response.raise_for_status()


def upload_service_request_attachment(
    request_id,
    filename,
    content_type,
    payload,
):
    if content_type not in ALLOWED_ATTACHMENT_TYPES:
        return None, 'invalid_type'
    if len(payload) > MAX_ATTACHMENT_BYTES:
        return None, 'too_large'
    if not payload:
        return None, 'empty'

    config = _supabase_config()
    if config is None:
        return None, 'gateway_unconfigured'
    rest_url, supabase_url, headers = config
    extension = (filename or '').rsplit('.', 1)[-1].lower()[:8] or 'bin'
    storage_path = f'{request_id}/{uuid4().hex}.{extension}'

    try:
        response = requests.post(
            f'{supabase_url}/storage/v1/object/{BUCKET}/{storage_path}',
            headers={
                **headers,
                'Content-Type': content_type,
                'x-upsert': 'true',
            },
            data=payload,
            timeout=30,
        )
        response.raise_for_status()
        row_response = requests.post(
            f'{rest_url}/{ATTACHMENTS_TABLE}',
            headers={**headers, 'Prefer': 'return=representation'},
            json={
                'service_request_id': request_id,
                'file_name': filename,
                'file_type': content_type,
                'file_size_bytes': len(payload),
                'storage_path': storage_path,
                'file_url': None,
            },
            timeout=15,
        )
        row_response.raise_for_status()
        rows = row_response.json()
        return (rows[0] if rows else None), None
    except (requests.RequestException, ValueError) as exc:
        logger.error('Supabase service-request attachment failed: %s', exc)
        return None, 'unreachable'


def create_service_request_message(
    request_id,
    ward,
    sender_name,
    user_id,
    message,
):
    blocked = training_write_blocked()
    if blocked:
        return None, blocked
    request_row, error = fetch_service_request(request_id, ward)
    if error:
        return None, error
    config = _supabase_config()
    rest_url, _, headers = config
    try:
        response = requests.post(
            f'{rest_url}/{MESSAGES_TABLE}',
            headers={**headers, 'Prefer': 'return=representation'},
            json={
                'service_request_id': request_id,
                'sender_type': 'councillor',
                'sender_portal_user_id': user_id,
                'sender_name': sender_name,
                'message': message,
                'read_by_councillor_at': None,
                'read_by_agent_at': None,
            },
            timeout=15,
        )
        response.raise_for_status()
        rows = response.json()
        return (rows[0] if rows else None), None
    except (requests.RequestException, ValueError) as exc:
        logger.error('Supabase service-request message failed: %s', exc)
        return None, 'unreachable'
