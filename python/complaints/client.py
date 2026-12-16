"""Server-side Supabase (PostgREST) client for the complaint gateway.

Reads the CMS's credentials from settings (loaded from the CMS repo's
.env.local, see council_portal.settings) and queries the Supabase REST API.

Security rules (PORTAL_PLAN.md §6.1/§6.4):
- The service-role key NEVER reaches the browser — only Django calls it.
- Query results are ALWAYS filtered by the caller's ward; the browser only
  ever sees rows for the authenticated councillor's own ward.
"""

import logging
from datetime import datetime, timedelta, timezone

import requests
from django.conf import settings

from accounts.features import training_write_blocked

logger = logging.getLogger(__name__)

COMPLAINTS_TABLE = 'complaints'

# A councillor may escalate a complaint only once it has been open this long.
ESCALATION_WINDOW_HOURS = 72

# Status values the CMS actually accepts (complaints_status_check).
# There is deliberately no 'escalated' status: escalation is expressed by
# raising `priority` to 'urgent', which complaints_priority_check allows.
STATUSES = frozenset({'submitted', 'inProgress', 'closed', 'resolved'})
PRIORITIES = frozenset({'normal', 'urgent'})

# A complaint in one of these states is finished; escalating is pointless.
FINAL_STATUSES = frozenset({'resolved', 'closed'})

ESCALATED_PRIORITY = 'urgent'

# Map the live Supabase schema onto the stable field names used by the portal.
COMPLAINT_FIELDS = (
    'id,reference_number,subject:title,status,priority,ward:ward_number,'
    'area:location_address,department:assigned_department,'
    'issue_type,description,received_channel:received_via,'
    'date_reported:created_at,created_at'
)


def _normalise_status(value):
    return (value or '').strip().lower()


def _supabase_config():
    """(rest_url, headers) or None when the gateway is not configured."""
    url = getattr(settings, 'SUPABASE_URL', '').rstrip('/')
    key = getattr(settings, 'SUPABASE_SERVICE_ROLE_KEY', '')
    if not url or not key:
        return None
    headers = {
        'apikey': key,
        'Accept': 'application/json',
    }
    # New sb_secret keys are API keys, not JWTs, and Supabase rejects them
    # when sent as Authorization bearer tokens. Legacy service-role keys are
    # JWTs and still require both headers for compatibility.
    if not key.startswith('sb_secret_'):
        headers['Authorization'] = f'Bearer {key}'
    return f'{url}/rest/v1', headers


# ── Storage (photo + pin) ────────────────────────────────────────────────
# `complaint-images` exists, is public, and already accepts uploads — probed
# against the live bucket before this was written. Photos therefore live in
# Supabase Storage, not Django media, because the CMS that consumes the
# complaint never sees this filesystem.
COMPLAINT_IMAGE_BUCKET = 'complaint-images'
MAX_PHOTO_BYTES = 5 * 1024 * 1024
# Kept to formats Pillow opens by default: ImageField validates the bytes
# before we ever reach this code, so a type we cannot open would fail there.
PHOTO_CONTENT_TYPES = {'image/jpeg', 'image/png', 'image/webp'}


def _storage_base():
    """(origin, headers) for Storage REST calls, or None if unconfigured."""
    config = _supabase_config()
    if config is None:
        return None
    rest_url, headers = config
    return rest_url.removesuffix('/rest/v1'), headers


def upload_complaint_image(path, content_type, payload):
    """Store a photo and return its public URL.

    Returns ``None`` when the gateway is not configured; raises ValueError
    when the caller handed us something that must not be stored, so the view
    can answer 400 rather than 502.
    """
    if content_type not in PHOTO_CONTENT_TYPES:
        raise ValueError(
            'Photo must be a JPEG, PNG, WebP or HEIC image.')
    if len(payload) > MAX_PHOTO_BYTES:
        raise ValueError('Photo must be 5 MB or smaller.')
    if not payload:
        raise ValueError('Photo is empty.')

    base = _storage_base()
    if base is None:
        return None
    origin, headers = base

    response = requests.post(
        f'{origin}/storage/v1/object/{COMPLAINT_IMAGE_BUCKET}/{path}',
        headers={**headers, 'Content-Type': content_type,
                 'x-upsert': 'true'},
        data=payload,
        timeout=30,
    )
    response.raise_for_status()
    return (f'{origin}/storage/v1/object/public/'
            f'{COMPLAINT_IMAGE_BUCKET}/{path}')


def fetch_complaints_for_ward(ward, *, limit=100):
    """Return ``(rows, total)`` for *ward*, newest first.

    ``rows`` is capped at *limit*, but ``total`` is the real row count from
    PostgREST's Content-Range header, so the UI can tell the difference
    between "this ward has 8 complaints" and "this ward has 400 and you are
    looking at the newest 100". ``total`` is None when the header is absent.

    Returns ``(None, None)`` when the gateway is not configured and
    ``(None, None)`` on failure — a down CMS must never break the portal
    (same best-effort policy as Authentik provisioning).
    """
    config = _supabase_config()
    if config is None:
        logger.warning(
            'Complaints gateway skipped: SUPABASE_URL / '
            'SUPABASE_SECRET_KEY (or SUPABASE_SERVICE_ROLE_KEY) '
            'not configured.',
        )
        return None, None  # None = not configured (distinct from "no rows")

    if not ward:
        return [], 0

    rest_url, headers = config
    try:
        response = requests.get(
            f'{rest_url}/{COMPLAINTS_TABLE}',
            headers={**headers, 'Prefer': 'count=exact'},
            params={
                # ward_number is text containing the bare ward number.
                'ward_number': f'eq.{ward}',
                'select': COMPLAINT_FIELDS,
                'order': 'created_at.desc',
                'limit': str(limit),
            },
            timeout=10,
        )
        response.raise_for_status()
        return response.json(), _total_from_content_range(response)
    except (requests.RequestException, ValueError) as exc:
        logger.error('Supabase complaints query failed (ward=%s): %s', ward, exc)
        return None, None


def _total_from_content_range(response):
    """Total matching rows from a PostgREST ``Content-Range: 0-99/412`` header."""
    headers = getattr(response, 'headers', None) or {}
    content_range = headers.get('Content-Range', '')
    if not isinstance(content_range, str):
        return None
    _, _, total = content_range.partition('/')
    try:
        return int(total)
    except ValueError:
        # PostgREST sends "*/412" only when it declines to count; anything
        # else malformed is equally untrustworthy.
        return None


def fetch_replies_for_complaint(complaint_id):
    """Return replies for a complaint, oldest first."""
    config = _supabase_config()
    if config is None:
        logger.warning('Complaints gateway skipped: Supabase not configured.')
        return None

    rest_url, headers = config
    try:
        response = requests.get(
            f'{rest_url}/report_replies',
            headers=headers,
            params={
                'complaint_id': f'eq.{complaint_id}',
                'select': 'created_at,body,from_staff,author_name',
                'order': 'created_at.asc',
            },
            timeout=10,
        )
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.error('Supabase replies query failed (complaint_id=%s): %s', complaint_id, exc)
        return None


def _fetch_one(complaint_id, ward):
    """Single complaint, or None when it is not in *ward*.

    Ward-scoped on purpose: a councillor must not be able to read or mutate
    a complaint belonging to another ward by guessing an id.
    """
    config = _supabase_config()
    if config is None:
        return None

    rest_url, headers = config
    response = requests.get(
        f'{rest_url}/{COMPLAINTS_TABLE}',
        headers=headers,
        params={
            'id': f'eq.{complaint_id}',
            'ward_number': f'eq.{ward}',
            'select': 'id,reference_number,title,status,priority,'
                      'ward_number,created_at',
            'limit': '1',
        },
        timeout=10,
    )
    response.raise_for_status()
    rows = response.json()
    return rows[0] if rows else None


def _parse_timestamp(value):
    """Parse a Supabase ISO timestamp into an aware datetime."""
    if not value:
        return None
    text = str(value).replace('Z', '+00:00')
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def create_complaint_reply(complaint_id, ward, body, author_name):
    """Create a user-side reply on a complaint that belongs to ``ward``."""
    blocked = training_write_blocked()
    if blocked:
        return None, blocked
    config = _supabase_config()
    if config is None:
        return None, {
            'detail': 'Complaints gateway is not configured.',
            'status': 503,
        }

    try:
        complaint = _fetch_one(complaint_id, ward)
    except (requests.RequestException, ValueError) as exc:
        logger.error(
            'Supabase complaint lookup failed (%s): %s',
            complaint_id,
            exc,
        )
        return None, {
            'detail': 'Complaint system is unreachable right now.',
            'status': 502,
        }

    if complaint is None:
        return None, {
            'detail': 'Complaint not found in your ward.',
            'status': 404,
        }

    rest_url, headers = config
    try:
        response = requests.post(
            f'{rest_url}/report_replies',
            headers={**headers, 'Prefer': 'return=representation'},
            json={
                'complaint_id': complaint_id,
                'body': body,
                'from_staff': False,
                'author_name': author_name,
            },
            timeout=10,
        )
        response.raise_for_status()
        rows = response.json()
        return (rows[0] if isinstance(rows, list) and rows else None), None
    except (requests.RequestException, ValueError) as exc:
        logger.error(
            'Supabase reply insert failed (complaint_id=%s): %s',
            complaint_id,
            exc,
        )
        return None, {
            'detail': 'Could not send the reply right now.',
            'status': 502,
        }


def escalation_deadline(complaint):
    """When the complaint becomes eligible for escalation, or None."""
    created = _parse_timestamp(complaint.get('created_at'))
    if created is None:
        return None
    return created + timedelta(hours=ESCALATION_WINDOW_HOURS)


def can_escalate(complaint, *, now=None):
    """Has this complaint been open long enough, and is it still open?"""
    if _normalise_status(complaint.get('status')) in FINAL_STATUSES:
        return False
    if _normalise_status(complaint.get('priority')) == ESCALATED_PRIORITY:
        return False
    deadline = escalation_deadline(complaint)
    if deadline is None:
        return False
    return (now or datetime.now(timezone.utc)) >= deadline


def escalate_complaint(complaint_id, ward, reason=''):
    """Escalate a complaint in *ward*, or report why that is not allowed.

    Returns ``(complaint, error)`` where exactly one is set. ``error`` is a
    dict carrying ``detail`` and an HTTP status code.
    """
    blocked = training_write_blocked()
    if blocked:
        return None, blocked
    config = _supabase_config()
    if config is None:
        return None, {
            'detail': 'Complaints gateway is not configured.',
            'status': 503,
        }

    try:
        complaint = _fetch_one(complaint_id, ward)
    except (requests.RequestException, ValueError) as exc:
        logger.error('Supabase complaint lookup failed (%s): %s', complaint_id, exc)
        return None, {
            'detail': 'Complaint system is unreachable right now.',
            'status': 502,
        }

    if complaint is None:
        return None, {'detail': 'Complaint not found in your ward.', 'status': 404}

    if not can_escalate(complaint):
        status_text = _normalise_status(complaint.get('status'))
        if status_text in FINAL_STATUSES:
            detail = f'This complaint is already {status_text}.'
        elif _normalise_status(complaint.get('priority')) == ESCALATED_PRIORITY:
            detail = 'This complaint has already been escalated.'
        else:
            detail = ('A complaint can only be escalated after '
                      f'{ESCALATION_WINDOW_HOURS} hours.')
        return None, {'detail': detail, 'status': 400}

    # Escalation = urgent priority. The CMS has no 'escalated' status, and
    # `priority` is the only column that carries "this needs attention now".
    rest_url, headers = config
    try:
        response = requests.patch(
            f'{rest_url}/{COMPLAINTS_TABLE}',
            headers={**headers, 'Prefer': 'return=representation'},
            params={'id': f'eq.{complaint_id}', 'ward_number': f'eq.{ward}'},
            json={'priority': ESCALATED_PRIORITY},
            timeout=10,
        )
        response.raise_for_status()
        rows = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.error('Supabase escalation failed (%s): %s', complaint_id, exc)
        return None, {
            'detail': 'Could not escalate the complaint right now.',
            'status': 502,
        }

    return (rows[0] if rows else
            {**complaint, 'priority': ESCALATED_PRIORITY}), None


def create_complaint(fields):
    """Insert a complaint and return the created row, or ``(None, error)``."""
    blocked = training_write_blocked()
    if blocked:
        return None, blocked
    config = _supabase_config()
    if config is None:
        return None, {
            'detail': 'Complaints gateway is not configured.',
            'status': 503,
        }

    rest_url, headers = config
    try:
        response = requests.post(
            f'{rest_url}/{COMPLAINTS_TABLE}',
            headers={**headers, 'Prefer': 'return=representation'},
            json=fields,
            timeout=10,
        )
        response.raise_for_status()
        rows = response.json()
    except requests.HTTPError as exc:
        logger.error('Supabase complaint insert failed: %s — %s', exc,
                     getattr(exc.response, 'text', '')[:500])
        return None, {
            'detail': 'Could not log the complaint right now.',
            'status': 502,
        }
    except (requests.RequestException, ValueError) as exc:
        logger.error('Supabase complaint insert failed: %s', exc)
        return None, {
            'detail': 'Could not log the complaint right now.',
            'status': 502,
        }

    return (rows[0] if rows else fields), None
