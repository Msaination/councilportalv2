# ECOP — Emalahleni Council Portal

A cloud-native Digital Asset Management solution: **Create once, reimagine everywhere.**

**Stack**: React Next.js (Server Actions + Turbopack) · Django REST Framework (JWT) · PostgreSQL · Shadcn UI · Tailwind CSS · Docker

**Last updated:** 13 December 2026

---

## Architecture

```
┌──────────────┐        ┌────────────────────┐        ┌──────────────┐
│  Next.js 16  │  HTTP  │  Django 6 + DRF    │  SQL   │  PostgreSQL  │
│  (App Router │        │  (JWT Auth + API)  │        │  (Docker)    │
│   + Actions) │        │                    │        │              │
│ localhost:300│◀──────▶│  localhost:8000    │◀──────▶│  (db + pgAdmin)│
└──────────────┘   JWT  └────────────────────┘        └──────────────┘
       │                        │
       │                        └─ media volume (uploads persist)
       │
       └─ S3-ready storage backend (swap local → S3)
```

### Deployment topology (4 December 2026)

The portal is now split across two hosts, with Apache as the single public entry point:

```
Browser
   │
   ▼
https://www.emalahleni.gov.za  (Apache 2.4, :443)
   ├── /ecop/*   → 302 redirect → https://elmcop.vercel.app/*      (Next.js on Vercel)
   ├── /api/*    → http://172.20.17.98:8000/api/*                  (Django + DRF)
   ├── /admin/*  → http://172.20.17.98:8000/admin/*
   ├── /media/*  → C:/xampp/htdocs/ecop/python/media               (Alias, from disk)
   └── /static/* → C:/xampp/htdocs/ecop/python/staticfiles         (Alias, collectstatic)
```

- The hosted UI is **https://elmcop.vercel.app** (Netlify mirror: `https://elmcop.netlify.app`).
- `/ecop` is **retired on-prem**: it 302-redirects to Vercel, stripping the `/ecop` prefix while preserving path and query string. The local Next.js server on `:3002` is no longer routed and may be stopped.
- Django has **no script prefix** (`FORCE_SCRIPT_NAME` empty) — the API lives at the site root. `STATIC_URL`/`MEDIA_URL` are `/static/` and `/media/`; `STATIC_ROOT` is `python/staticfiles/`.
- Apache terminates TLS, so `SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')` keeps absolute media/CSRF URLs on `https`.
- Cross-origin access is allowed for the on-prem origin, Netlify, the Vercel production alias and per-deploy Vercel preview hostnames (regex, see §5).

## Core Features

| Category | Features |
|---|---|
| **Asset Management** | Multi-file upload + drag-drop, subfolders, bulk select/delete, preview (PDF/img/audio/video), download tracking, **recursive file counts** on parent folders |
| **Multi-tenancy** | Teams/workspaces with isolated asset storage |
| **Client Sharing** | Time-limited, password-protected share links |
| **Social** | Comments, ratings (1–5 stars), activity feeds |
| **Profiles** | Self-service username, email, SA cell number, avatar, bio, password change |
| **Calendar** | Meetings month view with highlighted meeting days, My/All filter, day drill-down, links to resources/files |
| **Complaints** | Ward-scoped complaint list from the CMS gateway, status/priority chips, **collapsible reply thread** (chat view) |
| **Service Requests** | Councillor-created municipal service requests, directorate/department routing, attachments, status timeline, and chat thread |
| **Access control** | Superadmin-granted capabilities, employee numbers, forced first-login password change |
| **Data Protection** | RBAC, audit logs, file encryption at rest (planned) |
| **Admin Panel** | Statistics dashboard, user/team management, audit trail |
| **Meeting Archive** | Per-meeting permanent resource folder (`Archive/<year>/<meeting>/`) — **planned, see §7** |
| **Responsive UI** | Mobile-first: off-canvas nav drawer, compact calendar grid + day agenda, stacked complaint cards |

---

## Access Model — Accounts, Authentication & Authorization

Three separate questions, three separate layers. Keep them separate or the system becomes confusing:

- **Authentication** = *who you are* (login, JWT tokens).
- **Accounts / tenancy** = *where you belong* (teams, membership, active workspace).
- **Authorization** = *what you may do* (capabilities, folder ACLs, team roles).

```
Login (AuthN) → Identity (User)
                    │
        ┌───────────┴────────────┐
        │                        │
  Accounts/tenancy         Authorization
  (where you work)         (what you can do)
  Team + Membership        ├─ Capabilities (feature switches)
  UserProfile.active_team  ├─ Team membership (data partition)
                           ├─ Category ACL (folder access)
                           └─ Team role (team admin only)
```

### The four authorization layers

| Concept | Question it answers | Implemented by | Configured in |
|---|---|---|---|
| **Authentication** | "Who is this request?" | SimpleJWT + session auth, `IsAuthenticated` | `/login`, `frontend/lib/api.ts` |
| **Accounts / tenancy** | "Which workspace do I belong to?" | `Team`, `Membership`, `UserProfile` | `/dashboard/team`, `python/accounts/models.py` |
| **Capabilities** | "Which *features* may I use?" | Django permissions `accounts.view_teams`, `documents.share_files`, `accounts.edit_employee_numbers`; `manage_access` = superuser | `/dashboard/access`, Django admin |
| **Content ACL** | "Which *folders/assets* may I see?" | `Category.access_groups/access_users`, per-file equivalents, `Category.is_shareable` | Django admin → Categories/Files |
| **Team role** | "May I administer this team?" | `Membership.role` = owner / admin / member | `/dashboard/team` |
| **Platform admin** | "May I do anything?" | `is_superuser` (bypass), `is_staff` (stats) | Django admin |

**Key separation:** Django **Groups** ("Councillors", "TopManagement") are *content roles* used only by the Category ACL. **Teams** are *data partitions*. A group never grants team access, and a team role never grants extra folder access.

### Decision order (single source of truth)

Every category/file read in `python/documents/models.py` runs the same helper.
ACLs are resolved from the nearest folder that declares one, so a subfolder can
be tighter — or reassigned — without touching its parent:

```
1. superuser?                          → allow
2. is_published?                       → else deny
3. resolve nearest ACL up the chain    → team, groups, users
4. none of the three named?            → deny (least privilege)
5. user named in access_users?         → allow
6. team set and user not a member?     → deny
7. no user/group allowlist?            → allow (the whole committee)
8. user in an allowed group?           → allow, else deny
```

Each dimension is inherited independently: a folder that names a team but no
groups keeps whatever groups its ancestors named, and vice versa. A subfolder's
own `team` **replaces** the inherited one; a subfolder's allowlist **stacks** on
top of it.

Then:

| Action | Extra rule |
|---|---|
| **View/download file** | file ACL **and** its category ACL must both pass (cascade) |
| **Create share link** | `share_files` capability **and** `category.is_shareable=True` **and** view access |
| **Public share link** | token + optional password — intentionally bypasses login/ACL, so the gates above matter |
| **View Teams** | `view_teams` capability |
| **Manage team members** | superuser, or `owner`/`admin` membership |
| **Manage capabilities** | superuser only |

Effective rules:

```
can_view  = superuser
          OR (published AND granted_by_nearest_acl)
can_share = (superuser OR share_files) AND category.is_shareable AND can_view
can_admin = superuser OR membership.role ∈ {owner, admin}
```

### Worked example

Setup: teams **COUNCIL** ← **SECTION 79** ← **Technical Services**; folders
`SECTION 79` (team SECTION 79) and `SECTION 79 / Corporate Services` (team
SECTION 79, `access_users = [admin]`).

| Step | alice (SECTION 79) | admin (superuser) | carol (COUNCIL only) |
|---|---|---|---|
| Authenticated | ✅ | ✅ | ✅ |
| Published | ✅ | ✅ | ✅ |
| `SECTION 79` | ✅ member | ✅ superuser | ❌ → **404** |
| `SECTION 79 / Technical Services` | ✅ inherits team | ✅ | ❌ → **404** |
| `SECTION 79 / Corporate Services` | ❌ named users only → **404** | ✅ | — |

carol is a member of the *parent* committee, which grants nothing: the hierarchy
records reporting lines, not access.

### Modelling subgroups

Django groups are **flat** — there is no native nesting. Use:

- **Folder hierarchy** → the Category tree (`SECTION 79 > Technical Services > 2026 Budget`).
- **Committee hierarchy** → `Team.parent` (COUNCIL > SECTION 79). Organisational only.
- **Role hierarchy** → separate flat groups (`Councillors`, `Councillors-Finance`).
- **Access inheritance** → grant on the highest folder possible; rules inherit down the tree, and a subfolder may narrow them.
- A true nested-group model would require a new `GroupHierarchy` model — only if committees outgrow flat groups.

Rule of thumb: **hierarchy lives in the folder tree and the committee tree, not in the group tree.**

### Who configures what

| Task | Who | Where |
|---|---|---|
| Create users (with employee number + default password) | Superadmin | `/dashboard/access` |
| Edit employee numbers | Superadmin or users granted `edit_employee_numbers` | `/dashboard/access` |
| Create users/groups, assign users to groups | Superadmin | Django admin |
| Grant `view_teams` / `share_files` | Superadmin | `/dashboard/access` |
| Create teams, add/remove members, switch workspace | Superadmin, team owner/admin | `/dashboard/team` |
| Set folder visibility, mark confidential (`is_shareable`) | Superadmin | Django admin → Categories |
| Assign a document's committee (`team`) | Superadmin | Django admin → Files |
| Create share links for non-confidential assets | Anyone with `share_files` | Asset detail page |
| Rename a user (login handle) | Superadmin / access manager | `/dashboard/access` → pencil, or Django admin Users |
| Set group category (MMC, Manager, …) | Superadmin / access manager | `/dashboard/access` → Group column, or Django admin |
| Assign a ward | Superadmin / access manager / employee editor | `/dashboard/access` → Edit ward |
| Grant ward switching | Superadmin / access manager | `/dashboard/access` → "Switch wards: allowed" |
| Log in as another user | Superadmin only | `/dashboard/access` → Switch |

### Caveats

1. **Access is denied by default.** A folder or unfiled document that names no
   committee, group or user is invisible to everyone but superusers. The "PORTAL
   LIBRARY" root and its `Councillor's Pack` child are in exactly this state and
   are closed to councillors until an audience is named.
2. **Committees nest, but nesting grants nothing.** `accounts.Team.parent` records
   reporting lines (SECTION 79 and SECTION 80 sit under COUNCIL). Membership of a
   parent does not open a child's documents — folder ACLs stay authoritative.
3. **`active_team` is a workspace selector, not a permission.** Reads use the
   union of a user's memberships; uploads no longer copy the active team onto the
   file at all.
4. **Uploaded files start with no committee.** An administrator assigns one in
   Django admin; until then the folder decides visibility.
5. **Individual whitelist (`access_users`) beats every other rule except superuser**
   — including committee membership. Naming someone is how you let a non-member in.
6. **Share links are bearer tokens** — revoke them from `/dashboard/shared`;
   disabling `is_shareable` kills existing links immediately.
7. **`is_staff` sees global statistics; `is_superuser` bypasses ACL and manages
   access** — keep the two distinct.
8. **A committee cannot be its own ancestor.** `Team.clean()` and the API
   serializer both reject cycles; deleting a parent promotes its sub-committees.

### Rules that keep it coherent

1. **Teams partition data** — never use a team to express a role.
2. **Groups express content roles** — never use a group to grant features.
3. **Capabilities express features** — never encode them in team roles or folder ACLs.
4. **Folder ACL expresses sensitivity** — grant at the highest folder, mark confidential folders non-shareable.

### Feature modules & switches

`accounts/features.py` is the single registry. A module is usable only when
**all three** gates pass:

1. **Module switch** — `FEATURE_*_ENABLED` settings/env flags, applied to
   everyone including the superadmin. Turning a module off hides its nav and
   returns 403 from its API; data is never deleted.
2. **Entitlement** — a Django permission (or an owner/admin membership for
   committee analytics) granted from `/dashboard/access`.
3. **Scope** — the existing data rules: team membership, `Category.can_view`,
   and `UserProfile.ward`.

| Module | Capability | Default |
|---|---|---|
| Resources | core | on |
| Content management | `documents.manage_content` | superadmin only |
| Client sharing | `documents.share_files` | on |
| Comments / ratings | `documents.comment`, `documents.rate` | granted to new members |
| Calendar view / manage | `calendar_app.view_meetings`, `calendar_app.manage_meetings` | view for members, manage for staff |
| Meeting archive | `calendar_app.archive_meetings` | **off** until v1 ships |
| Complaints gateway | `complaints.view_complaints`, `complaints.escalate_complaints` | granted to new members |
| Service requests | `service_requests.use_service_requests` | granted to new members |
| Analytics (platform) | `documents.view_platform_stats` | staff, or granted analyst |
| Document health | `documents.view_document_health` | staff / committee owner, or granted |
| Committee administration | `accounts.manage_teams` | superadmin, or granted |
| Access administration | `accounts.manage_access`, `accounts.edit_employee_numbers` | superadmin, or granted |
| Ward switching | `accounts.switch_wards` | only when granted (see §Ward switching) |

`GET /api/auth/me/` returns `features` (module enabled **and** user entitled)
alongside `capabilities`. The sidebar and route guards read `features`; every
API endpoint enforces the same capability and module switch server-side.
New portal-created users receive the ordinary-member capabilities by default;
the superadmin can revoke any of them. Complaints and service-request
capabilities can also be explicitly disabled for a Django superuser without
removing that account's other administrative privileges.

---

### User administration (December 2026)

Access Control (`/dashboard/access`) is now the single place for the whole user
lifecycle. Everything below is enforced server-side as well as in the UI.

#### Roster grouping

`UserProfile.group_category` records the administrative role a person holds. It
is **descriptive only** — it grants no access, unlike Django groups (ACLs) or
capabilities (features).

| Value | Label |
|---|---|
| `mayor` | Mayor |
| `speaker` | Speaker |
| `whip` | Chief Whip |
| `mmc` | MMC |
| `mpac` | MPAC |
| `ward_councillor` | Ward Councillor |
| `pr_councillor` | PR Councillor |
| `executive_director` | Executive Director |
| `manager` | Manager |
| `official` | Official |
| `technical_support` | Technical Support |
| `other` | Other |

- The councillor importer sets `ward_councillor` / `pr_councillor`
  automatically from the MP312 `representation` column
  (`manage.py import_councillors tmp/MP312.csv --update-existing`).
- In Access Control it is an inline dropdown per row; in Django admin it is a
  list column, a list filter, an editable list cell, and a "Roster profile"
  inline on the User page.

#### Usernames are administrative

A username is the login handle and the key the audit trail and Authentik use, so
it is changed only by an access manager — from the pencil beside the name in
Access Control, or in Django admin. `PATCH /api/profile/` ignores `username`
(it is `read_only` on `ProfileSerializer`); the profile page shows it disabled
with "Managed by the administrator."

#### Wards: assignment and switching

A ward scopes a user to that ward's CCMS complaints and service requests
(§6.7). Two separate things:

| Field | Meaning | Set by |
|---|---|---|
| `UserProfile.ward` | the councillor's own ward | Access Control → Edit ward (Wards 1–36) |
| `UserProfile.active_ward` | the ward currently being worked in | the user, if granted `accounts.switch_wards` |

```
working_ward(user):
    if user may switch and active_ward is set → active_ward
    else                                       → ward
```

Every complaints/service-request query, write and photo path resolves through
`working_ward()`, so a switched user genuinely reads only that ward's data.

- `GET/POST /api/profile/ward/` — read or choose (`{ "ward": 9 }`, `null` clears).
  Non-switchers receive **403**; ward must be 1–36.
- The header shows a **Working ward** selector only for users who may switch;
  changing it reloads so CCMS and Service Requests refetch.
- Users without the capability are pinned to their profile ward and are
  unaffected by any selection.

> Security: `switch_wards` lets a user read *any* ward's complaints. Treat it as
> a supervisor/oversight capability, not a default for every councillor.

#### Signing in as another user (support tool)

A superadmin may switch into any non-superuser account to reproduce a problem
they report.

- `POST /api/auth/impersonate/<user_id>/` — superuser only; targeting another
  superuser is refused (403). Returns the target's JWTs plus the admin's own.
- The frontend parks the admin session in localStorage (`impersonation_admin`)
  and shows an amber bar: *"Viewing the portal as X — Return to admin."* The bar
  needs no password to return, and logout discards it.
- The ordinary role rules apply throughout: the sidebar, capabilities and
  folder ACLs all reflect the impersonated user, including the forced
  password-change page if that user is still onboarding.

> Not yet audited: an impersonation is not recorded anywhere beyond the request
> log. Add an `ImpersonationLog` (admin, target, timestamp) before using this in
> production regularly.

## Performance — stress-test findings (13 December 2026)

### Symptom

Production `/dashboard` was slow once more than ~50 users were signed in,
especially for councillors. Admin (superuser) sessions looked fine.

### Root cause

The dashboard's category-tree call
`GET /api/categories/?include_locked=1` was measured locally with the real data
(46 folders, 202 files):

| Caller | Queries before |
|---|---|
| Superuser | ~1 per folder (ACL short-circuits) |
| **Councillor / PR councillor** | **> 9,000** |

Three compounding problems in `documents/serializers.py`:

1. `_visible_total()` recursed the whole subtree **for every node** and called
   `can_view()` at each step — quadratic per branch.
2. `_nearest_acl()` / `_acl_chain()` walked to the root per node and queried the
   group/user M2Ms one row at a time (only `children` was prefetched, one level).
3. `get_file_count()` loaded every file and ran `can_view()` in Python.

Each hold of a worker for seconds on a 9,000-query request, multiplied by
concurrent gate users, queued the request backlog and made every page slow.

A second, smaller cost: the dashboard resolved the session **three times** —
the layout's own `checkJwtAuth()`, then `AuthProvider`, then the dashboard page —
and the layout **serialised** rendering behind the first network call.

### Fixes

| Change | Result |
|---|---|
| New `ACLResolver` (`documents/models.py`): loads folders + ACLs + the caller's committees/groups + file counts + first images **once per request**, answers from memory | — |
| Serializer uses the resolver and shares it via the request; subtrees memoised (a locked parent used to be serialised twice) | — |
| Prefetch dropped to `access_groups, access_users`; children come from the resolver, not per level | — |
| **Category tree queries** | **> 9,000 → 10**, constant for any user/tree size |
| `DashboardShell` consumes `AuthProvider`'s session; dashboard page reads `user.features` | **3 → 1** `/api/auth/me/` per load |
| `document-health` failure degrades gracefully | one revoked capability no longer blanks the dashboard |

### Verification

- Serializer output compared **byte-for-byte** against the previous
  implementation for admin, ward and PR councillors: identical (tree shape,
  `can_view`, `file_count`, `total_file_count`, `cover_url`).
- Full `documents` suite: 119/119. (One test caught a real regression — locked
  folders reported `file_count: 1`; the resolver now returns 0 for a locked
  node, matching the old per-file `can_view` cascade.)

### Still worth doing

1. Gunicorn/waitress with multiple workers and `CONN_MAX_AGE` (new connections
   per request are costly under load).
2. Serve `media/` (avatars, documents) from a CDN or S3 rather than Django.
3. Load-test with 50+ concurrent councillors to confirm the backlog is gone.

## Current Status: MVP Core Complete

### ✅ Phase 1-8 (ECOP Foundation)
All 8 phases complete. The existing `documents` app (Category, StoredFile, Comment, Rating, DownloadLog, UploadLog) is the perfect foundation for DAM assets.

---

## Current Status: MVP Complete ✅

All 8 phases + dashboard UI complete. Full stack running and verified.

### Completed Deliverables

| Phase | Scope | Status |
|---|---|---|
| 1-8 (Backend) | Django app, models, API, JWT auth, ACL, seeding | ✅ Complete |
| 5 (Frontend Shell) | Pages, components, auth, preview | ✅ Complete |
| 6 (Preview Polish) | Content-type resolution, comments fetch | ✅ Complete |
| 7 (Admin Stats) | Stats endpoints + dashboard home | ✅ Complete |
| 8 (Hardening) | JWT auth, seed_portal command, Docker media | ✅ Complete |
| Client sharing | `SharedLink` (expiry + password), public share page, `/dashboard/shared` | ✅ Complete |
| Multi-tenancy | `accounts` app: Team/Membership/UserProfile, team-scoped assets, `/dashboard/team` | ✅ Complete |
| Capabilities | Superadmin grants `view_teams` / `share_files`; per-category sharing policy (`is_shareable`) blocks confidential folders | ✅ Complete |
| User profiles | Self-service username, email, SA cell number, bio, avatar upload, password change | ✅ Complete |
| Employee numbers | Unique `S`-prefixed (7 chars), editable only by superadmin/assigned editors; new users get default password + forced first-login change | ✅ Complete |
| Calendar | Meetings month view + sticky upcoming sidebar; `/dashboard/calendar` and standalone `/calendar`; My/All filter; clickable dates → day view; meeting times link to related resource/file/meeting; staff CRUD | ✅ Complete |
| Tests | 87 backend tests at MVP; accounts suite alone is now 57 (uniqueness, auth config, forced password change) | ✅ Complete |
| Dashboard UI | Sidebar, header, resource/file pages | ✅ Complete |
| Resource rename | "Collection"/"Documents" → **Resource**; "Asset" → **File**; subcategories → **Subfolders**; consistent across UI + admin | ✅ Complete |
| Recursive file counts | `Category.total_file_count` — parent folders now report files held in their subfolders instead of `0` | ✅ Complete |
| Mobile-first navigation | Off-canvas drawer for phones and tablet portrait, hamburger in header, overlay + close button, auto-close on nav click; inline sidebar only for landscape tablets/desktop | ✅ Complete |
| Calendar redesign | Highlighted meeting days (tint + bold number + count badge + legend), compact mobile grid, per-day agenda panel, day-detail page with time rail and working `#meeting-<id>` deep links | ✅ Complete |
| Complaint replies | `report_replies` fetched via the gateway; accordion chat view with `from_staff` styling and author attribution | ✅ Complete |
| Service requests | Ward-scoped ECoP request form; Supabase tables, attachments, status history, chat messages, and Next.js thread UI | ✅ Complete |
| Hosted frontend cutover | Next.js deployed on Vercel (`elmcop.vercel.app`); `/ecop` on Apache 302-redirects there with path/query preserved; on-prem `:3002` retired | ✅ Complete |
| API relocated to site root | Django served at `https://www.emalahleni.gov.za/api|admin|media|static` (no `/ecop` prefix, `FORCE_SCRIPT_NAME` empty) | ✅ Complete |
| Service request chat | `/api/service-requests/<id>/messages/` + attachment upload; ward-scoped, 4 dedicated tests | ✅ Complete |
| Complaint cards | 2-column responsive grid; icon pills for reference / department / issue type / priority / area / channel | ✅ Complete |
| Councillor identity | `UserProfile` gains `political_party`, `representation` (ward\|pr), `pr_seat`, `ward_code` from the MP312 gazette; PR-seat check constraint; party is a plain column, never a Group | ✅ Complete |
| Unique identity data | `cell_number` + `employee_number` unique; `email` uniquely indexed case-insensitively via partial index (`WHERE email <> ''`); absence stored as `NULL` so many users may omit them | ✅ Complete |
| Optional identity at signup | `email`, `cell_number`, `employee_number` are optional on `POST /api/access/users/`; `first_name` / `last_name` accepted | ✅ Complete |
| Roster import | `manage.py import_councillors` (MP312 CSV, idempotent, `--dry-run`/`--update-existing`/`--group`); `manage.py backfill_identity_data` for NULL placeholders | ✅ Complete |
| SSO gating | Public `GET /api/auth/config/`; login page shows the SSO button only when OIDC is configured. Authentik deferred, not deleted | ✅ Complete |
| Default password | `settings.DEFAULT_NEW_USER_PASSWORD` (env-overridable) = `#ECOP26-31`; forced change on first login | ✅ Complete |
| Committee folder scoping | Migration `0011_scope_committee_folders` binds 9 committee folders to their committee; LIBRARY + Councillor's Pack left unscoped | ✅ Complete |
| Team inheritance down the folder tree | `_acl_chain`/`_nearest_acl` walk the folder chain, resolving team/groups/users from the nearest folder that declares one | ✅ Complete |
| Fine-grained subfolder ACL | A subfolder's own team **replaces** the inherited one (branch reassignment); a group/user allowlist **stacks** on top. Tests model SECTION 79 vs SECTION 80 | ✅ Complete |
| Exclusive allowlists | Naming users or groups makes a folder exclusive — committee membership alone no longer opens `SECTION 79 / Corporate Services` | ✅ Complete |
| Deny by default | A folder or unfiled document naming nobody is visible only to superusers. Least privilege, fail-closed | ✅ Complete |
| Committee hierarchy | `accounts.Team.parent` (self-FK, `SET_NULL`), `ancestors`/`descendant_ids`/cycle guard; SECTION 79 + SECTION 80 nest under COUNCIL. Organisational only — grants no document access | ✅ Complete |
| Calendar ACL gating | `MeetingSerializer` adds `can_open_folder` and filters `attachments`/`file` through `StoredFile.can_view`; dates and times stay visible, records do not | ✅ Complete |
| Locked-folder UI | Soft-red tiles for restricted folders (dashboard + subfolders + tree), soft-green for open ones; locked children listed with `can_view:false` and zero counts | ✅ Complete |
| Upload team assignment | `StoredFile.team` is no longer inferred from the uploader or active workspace; an administrator assigns it in Django admin | ✅ Complete |
| Tests | 239+ backend tests (`accounts` 82, `documents` 110, `calendar_app` 23, `complaints` 20, `service_requests` 4) | ✅ Complete |

### Running Services

| Service | URL |
|---|---|
| Frontend (hosted, production) | https://elmcop.vercel.app (Netlify mirror: https://elmcop.netlify.app) |
| Public entry (Apache 2.4) | https://www.emalahleni.gov.za |
| Portal redirect | https://www.emalahleni.gov.za/ecop → **302** → https://elmcop.vercel.app |
| Backend (Django 6 + DRF) | http://172.20.17.98:8000 → https://www.emalahleni.gov.za/api/ |
| Admin | https://www.emalahleni.gov.za/admin/ (admin/admin123) |
| Media / static | https://www.emalahleni.gov.za/media/, `/static/` (served from disk) |
| JWT Login | POST https://www.emalahleni.gov.za/api/auth/token/ |
| On-prem Next.js (:3002) | **Stopped** — `/ecop` now redirects to the hosted UI |

Django is started in the project virtualenv (`python/.venv`) on `172.20.17.98:8000`
with `--noreload` and proxied by Apache; it is not exposed directly to the
internet. After code or `.env` changes, restart the process — `--noreload`
does not pick them up. PM2 (`ecosystem.config.js`) remains an option for
long-running hosts but is not used for the current Apache/Vercel split.
If the API port is overridden, set `NEXT_PUBLIC_API_PORT` for the frontend too.

### Next Steps (when resuming)

1. **Meeting Archive** — per-meeting permanent resource folders (design complete, see §7)
2. **Production Docker** — fix frontend image build (`pnpm` build-script approval)
3. **S3 storage** — `django-storages` + `boto3` (prerequisite for archive immutability)
4. **CI/CD** — GitHub Actions running `python manage.py test` + `next build`

---

## 2. Backend — `documents` app

### 2.1 Models

```python
class Category(models.Model):
    parent = models.ForeignKey('self', null=True, blank=True,
                               on_delete=models.CASCADE, related_name='children')
    title = models.CharField(max_length=255)
    slug = models.SlugField(unique=True)          # Phoca "alias"
    description = models.TextField(blank=True)
    image = models.ImageField(upload_to='categories/', blank=True)
    # ACL
    access_groups = models.ManyToManyField(Group, blank=True,
                                           related_name='category_access')
    access_users = models.ManyToManyField(User, blank=True,
                                          related_name='category_access')
    # Ownership
    owner = models.ForeignKey(User, null=True, on_delete=models.SET_NULL,
                              related_name='owned_categories')
    team = models.ForeignKey('accounts.Team', null=True, blank=True,
                             on_delete=models.CASCADE, related_name='categories')
    is_published = models.BooleanField(default=True)
    is_shareable = models.BooleanField(default=True)   # False = confidential
    ordering = models.PositiveIntegerField(default=0)

    # Planned for the meeting archive (§7)
    # is_archive  = models.BooleanField(default=False)
    # archived_at = models.DateTimeField(null=True, blank=True)

    @property
    def total_file_count(self):
        """Files in this category *and* all subfolders (recursive)."""
        count = self.files.filter(is_published=True).count()
        for child in self.children.all():
            count += child.total_file_count
        return count

class StoredFile(models.Model):
    class StorageKind(models.TextChoices):
        LOCAL = 'local'
        EXTERNAL = 'external'

    # Optional: files with no category live in the root Files area.
    category = models.ForeignKey(Category, null=True, blank=True,
                                 on_delete=models.SET_NULL,
                                 related_name='files')
    title = models.CharField(max_length=255)
    slug = models.SlugField(unique=True)           # auto-suffixed on collision
    description = models.TextField(blank=True)
    # Set by an administrator, never inferred from the uploader.
    team = models.ForeignKey('accounts.Team', null=True, blank=True,
                             on_delete=models.CASCADE, related_name='files')
    storage = models.CharField(choices=StorageKind.choices, default=StorageKind.LOCAL)
    local_file = models.FileField(upload_to='files/%Y/%m/', blank=True)
    external_url = models.URLField(blank=True)     # file on external server
    filesize = models.BigIntegerField(default=0)
    mime_type = models.CharField(max_length=100, blank=True)
    # ACL (same pattern as Category)
    access_groups = models.ManyToManyField(Group, blank=True)
    access_users = models.ManyToManyField(User, blank=True)
    owner = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    is_published = models.BooleanField(default=True)
    download_count = models.PositiveIntegerField(default=0)
    created / modified timestamps

class Comment(models.Model):
    content_type = FK to ContentType        # polymorphic: file OR category
    object_id = PositiveIntegerField()
    content_object = GenericForeignKey()
    user = FK(User)
    text = TextField()
    is_approved = BooleanField(default=True)
    created = DateTimeField(auto_now_add=True)

class Rating(models.Model):                  # 1–5 stars, one per user per object
    content_type / object_id / content_object   (generic)
    user = FK(User)
    value = PositiveSmallIntegerField(validators=[MinValueValidator(1),
                                                  MaxValueValidator(5)])
    unique_together: (content_type, object_id, user)

class DownloadLog(models.Model):             # statistics view
    file = FK(StoredFile, related_name='download_logs')
    user = FK(User, null=True)
    downloaded_at = DateTimeField(auto_now_add=True)
    ip_address = GenericIPAddressField(null=True)

class UploadLog(models.Model):
    file = FK(StoredFile, related_name='upload_logs')
    user = FK(User)
    uploaded_at = DateTimeField(auto_now_add=True)
    action = choices: created / replaced
```

### 2.2 ACL rules — deny by default, inherited down the tree

Enforced in one helper, `documents/models.py::_can_view`, used by every endpoint
and by the admin. Nothing is visible until something grants it.

```python
def _can_view(obj, user) -> bool:
    if user.is_superuser: return True
    if not obj.is_published: return False

    team_id, group_ids, user_ids = _nearest_acl(obj)   # nearest folder wins

    # Deny by default — a folder that names nobody grants nobody
    if team_id is None and not group_ids and not user_ids:
        return False

    if user_ids and user.pk in user_ids:               # named people outrank
        return True
    if team_id is not None and not is_member(user, team_id):
        return False

    # A folder that names users/groups is exclusive: committee is not enough
    if not user_ids and not group_ids:
        return True
    return bool(group_ids) and user_in_any_group(user, group_ids)
```

**Precedence:** superuser → named user → committee membership → group allowlist.

**Inheritance (least surprise, most specific wins):**
- `_acl_chain()` walks the object, then every enclosing folder, nearest first.
  Cycle-safe: keyed on `(model, pk)`, because a file and a folder routinely
  share an id.
- `_nearest_acl()` resolves **each dimension separately** — team, groups, users
  — from the nearest node that declares it. What a folder states applies; what
  it omits is inherited.
- A subfolder's own `team` **replaces** the inherited one rather than merging,
  so a single branch can be handed to another committee (SECTION 79 / Handover
  → SECTION 80) without SECTION 79 keeping a key to it.
- A group/user allowlist on a subfolder **stacks on top** of the inherited
  committee, so it can be tighter than its parent.
- Files keep a conservative double check: the folder chain always governs and a
  file's own ACL can only narrow it, never escape it.

**Consequences worth knowing:**
- A newly created folder or unfiled document is invisible to every
  non-superuser until an administrator names an audience. Forgetting to
  restrict now fails closed instead of disclosing.
- `total_file_count` is summed from readable files only — a reserved branch
  never inflates the count on the folder above it.
- Locked children are still listed (`can_view: false`, empty subtree, zero
  counts) so the UI can show them as locked rather than have them vanish.

**Uploads carry no committee of their own.** `StoredFile.team` is set by an
administrator, never inferred from the uploader or the active workspace; until
it is set, the containing folder's scoping governs.

- Share links require the `documents.share_files` capability, **and** the file's
  category must have `is_shareable=True`. Confidential folders such as
  "Annexures" should be marked non-shareable; existing links die immediately.
- Capabilities (`accounts.view_teams`, `documents.share_files`) are granted only
  by the superadmin via `/dashboard/access` or Django admin.
- Django groups double as council roles: `Councillors`, `TopManagement`,
  `Admin`, `Other`.

### 2.3 File type handling (preview / play / download)

Determined from `mime_type` / extension:

| Type | Extension | Behaviour |
|---|---|---|
| PDF | `.pdf` | inline preview (browser PDF viewer) |
| Image | `.png .jpg .jpeg .gif .webp` | `<img>` preview |
| Audio | `.mp3 .wav .ogg` | HTML5 `<audio>` player |
| Video | `.mp4 .webm` (`flv` → convert to mp4) | HTML5 `<video>` player |
| Other | everything else | download only |

API endpoint `GET /api/files/<id>/download/`:
1. ACL check → 403 if denied.
2. Increment `download_count`, write `DownloadLog`.
3. `local` → serve with `FileResponse` (X-Accel-Redirect friendly).
4. `external` → 302 redirect to `external_url`.

Upload endpoint accepts multipart POST, validates extension/size, computes
`filesize` + `mime_type`, writes `UploadLog`.

### 2.4 REST API (DRF)

```
/api/auth/login/            POST   session login (csrf)
/api/auth/me/               GET    current user + groups

/api/categories/            GET    visible tree/list (filtered by ACL)
/api/categories/<slug>/     GET    detail + children + files
POST/PUT/DELETE                    admin only

/api/files/?category=<slug> GET    list visible files in category
/api/files/<id>/            GET    metadata + preview type + rating summary
/api/files/<id>/download/   GET    ACL + counter + serve/redirect
/api/files/<id>/upload-replace/ POST admin/owner

/api/objects/<ct>/<id>/comments/  GET/POST
/api/objects/<ct>/<id>/ratings/   GET summary, POST (upsert own rating)

/api/complaints/            GET    ward-scoped list (Django → Supabase gateway)
/api/complaints/<id>/replies/ GET   reply thread for one complaint

/api/service-requests/      GET/POST  ward-scoped councillor service requests
/api/service-requests/<id>/  GET       request, attachments, messages, and status history
/api/service-requests/<id>/messages/ POST councillor chat message

/api/admin/stats/downloads/ GET    paginated DownloadLog (admin)
/api/admin/stats/uploads/   GET    paginated UploadLog (admin)
/api/admin/stats/summary/   GET    totals per file/category/user
```

Serializers expose computed fields: `preview_kind`, `can_download`,
`rating_avg`, `rating_count`, `comment_count`, and `total_file_count`
(recursive, on the category tree).

Note: `/api/complaints/` is served by a `ViewSet` + `DefaultRouter` in
`python/complaints/urls.py` — the replies route is a `@action(detail=True)`,
so it only resolves under a router (a plain `path()` would 404).

### 2.5 Django admin

Register all models with `raw_id_fields` for ACL M2Ms; statistics via
`DownloadLog`/`UploadLog` list views with date filters and CSV export action.

---

## 3. Frontend — Next.js

```
app/
  layout.tsx                     # root shell
  page.tsx                       # portal root (ACL-aware category tree)
  calendar/page.tsx              # standalone calendar
  files/[id]/page.tsx            # file detail: preview, comments, ratings
  login/page.tsx, login/oidc/    # password + Authentik SSO
  logout/, share/[token]/        # logout + public share view
  dashboard/
    layout.tsx                   # nav drawer + header shell (auth guard)
    page.tsx                     # stats + upcoming meetings + resources
    access/  analytics/  assets/ assets/[id]/
    calendar/ calendar/[date]/ calendar/meetings/[id]/
    categories/[slug]/           # ⚠ relocated from app/categories/
    collections/ collections/[slug]/
    complaints/  service-requests/  profile/  settings/  shared/  team/
components/
  app-sidebar (mobile drawer) · app-header (hamburger) · auth-provider
  calendar-app · category-tree · file-card · file-dropzone · preview
  comment-form · comment-list · star-rating
lib/
  api.ts                         # fetch wrapper + typed API surface
  file-types.ts                  # preview kind mapping
  meetings.ts                    # isoDay, meetingHref, formatters
  utils.ts                       # cn(), formatFileSize
```

Key behaviours:
- JWT auth (`access_token` in `localStorage`) with automatic refresh on 401;
  base URL resolved by `getApiBaseUrl()` so LAN clients hit the right host/port.
- `Preview` component switches on `preview_kind` from API.
- Mobile-first with tablet-aware orientation: `sm`/`md` start at 1024px, so
  Galaxy Tab and iPad **portrait** keep the off-canvas drawer, compact calendar
  and stacked cards; **landscape** (≥1024px and landscape) returns to the
  normal multi-column desktop layout. iPad Pro 12.9" portrait (exactly 1024px)
  gets an orientation media override so its grids stay stacked.
- Deep links (`#meeting-<id>`) are re-applied after async data loads, since the
  browser's native anchor scroll fires before the element exists.
- Tailwind styling; loading skeletons; 403/empty states for every list.

---

## 4. Phased Delivery

| Phase | Scope | Done when |
|---|---|---|
| **1. Scaffold** | `documents` app, models, migrations, admin registration, DRF installed | `makemigrations`/`migrate` pass, admin browsable |
| **2. Core API** | Categories + files CRUD ACL-filtered, auth endpoints | Authenticated user sees only permitted tree |
| **3. Files I/O** | Upload/download endpoints, logs, external URL support | Download increments stats; external 302 works |
| **4. Social** | Comments + ratings endpoints | Users can comment/rate files & categories |
| **5. Frontend shell** | Layout, login, category tree, file list | Portal navigable at :3000 |
| **6. Preview** | Preview component (pdf/img/audio/video) | PDFs preview inline, mp3 plays |
| **7. Admin stats** | Statistics pages + Django admin reports | Upload/download logs visible with filters |
| **8. Hardening** | Permissions polish, seed data, Docker media volume, docs | Full flow works in Docker |
| **9. Mobile & polish** | Off-canvas nav, calendar redesign, recursive counts, complaint replies | Usable on a phone; counts correct at any depth |
| **10. Councillor identity** | Gazette fields, unique identity data, roster import, SSO gating | 71 councillors importable; SSO hidden until configured |

---

## 4a. Training environment (staff practice)

Staff practise on a copy of the portal before touching the live one. It runs
the **same code** as production — the same commit — against its **own**
database and media. There is no "training mode" toggle inside the live portal:
two modes sharing one database is exactly the accident this design avoids.

```
                 GitHub main ──────────────► GitHub staging   (backend, auto fast-forward)
                    │                              │
        Vercel: main branch             Vercel: main branch
                    │                              │
        Django @ PROD host               Django @ TRAINING host
        ECOP_ENV=production              ECOP_ENV=staging
        POSTGRES: production             POSTGRES: ecop_training
        media: production                media: training copy
                    │                              │
        CCMS / Supabase (live)           CCMS: ecop-staging (§4b)
```

### What makes it safe

| Rail | Where | Behaviour |
|---|---|---|
| Environment identity | `settings.ECOP_ENV` | Defaults to `production`, so a host that forgets it still serves live traffic correctly. `staging`/`training`/`development` set `TRAINING_MODE`. |
| Gateway write guard | `accounts.features.training_write_blocked()` called inside `complaints/client.py` and `service_requests/client.py` | While `TRAINING_MODE` is on, a write is allowed **only** against the staging CCMS project (`STAGING_SUPABASE_URL`); anything else returns **403**. It sits below the views, so no caller can bypass it. |
| Visible banner | `components/training-banner.tsx`, fed by `environment` on `/api/auth/me/` | Amber strip on every dashboard page naming the environment. |
| Code parity | `.github/workflows/sync-staging.yml` | Every merge to `main` fast-forwards the **backend** repo's `staging` branch; `--force-with-lease` refuses to clobber a hand-made staging commit. The frontend (a submodule with its own repo) is deployed from `main`, so it needs no staging branch. |
| Data refresh | `scripts/refresh-training.sh` | Read-only `pg_dump` of production, restored into a scratch database, verified, then swapped in. Six interlocks; dry run by default. |

### Standing it up (once)

1. **Training DB + media folder** on the training host, and a `.env` whose
   `ECOP_ENV=staging` points `POSTGRES_*` at that database.
2. `git checkout staging` → `migrate` → `createsuperuser` → start the backend.
3. **Vercel**: a second project on the **`main` branch** (not `staging` —
   the sync workflow only fast-forwards the *backend* repo; the frontend is a
   submodule and its `staging` branch is stale) with `NEXT_PUBLIC_API_URL`
   pointing at the training API.
4. `scripts/refresh-training.sh --config …/training.env --apply`, then install
   `scripts/training.cron`.
5. Give staff the training URL. They use the same accounts; the copy has its
   own passwords.

### What staff can and cannot practise

| Area | Training copy |
|---|---|
| Sign in, password change, profile, avatars | ✅ (against the training DB) |
| Browse folders, documents, posters, meeting packs | ✅ |
| Calendars, meetings, committees, access control | ✅ |
| Admin tools, impersonation, ward switching | ✅ |
| **View** complaints and service requests | ✅ |
| **Log / reply / escalate** a complaint | ✅ against the staging CCMS (§4b); 403 until it is configured |
| **Create / reply to** a service request | ✅ against the staging CCMS; 403 until it is configured |

The write flows need a staging CCMS project — see §4b.

### Personal data

Complaint and service-request records are **not** copied (they live in
Supabase). Staff emails and mobile numbers **are** copied unless
`ANONYMISE_SQL` is configured; `scripts/anonymise-training.sql` replaces both
with fakes. Restrict access to the training host either way.

---

## 4b. CCMS staging schema (implemented)

A separate Supabase project, `ecop-staging`, holds the CCMS tables the portal
writes. Trainees can log, reply to and escalate complaints and create service
requests there; none of it is visible to the municipality. This is option A
from the original scope — the only option where a misconfiguration cannot
reach live data.

### How the guard decides

| Host | `SUPABASE_URL` | Result |
|---|---|---|
| production | production project | writes allowed (`TRAINING_MODE` off) |
| training | the project named by `STAGING_SUPABASE_URL` | writes allowed |
| training | unset | **403** — nothing to practise against |
| training | any other project (including production) | **403**, and settings **refuses to start** |

- [`accounts.features.training_write_blocked()`](./python/accounts/features.py)
  is the write-time rail; it sits below the views, so no caller can bypass it.
- [`council_portal.settings`](./python/council_portal/settings.py) raises
  `ImproperlyConfigured` at import when a training host has a CCMS configured
  that is not the staging project, so a bad `.env` fails at startup rather
  than at the first trainee click.

### One-time setup (staging project)

1. Create the Supabase project (`ecop-staging`).
2. Run the migrations in order — they are idempotent:
   - [`supabase/migrations/202612020001_create_service_requests.sql`](./supabase/migrations/202612020001_create_service_requests.sql)
     — service requests, messages, status history, attachments bucket.
   - [`supabase/migrations/202612170001_create_staging_ccms_schema.sql`](./supabase/migrations/202612170001_create_staging_ccms_schema.sql)
     — `complaints`, `report_replies`, `complaint-images` bucket.
3. Seed demo data:
   [`supabase/training/seed_demo_complaints.sql`](./supabase/training/seed_demo_complaints.sql)
   inserts 3 complaints per ward (108 total). The oldest is 96 h old, so
   escalation is testable; the rest exercise list, reply and detail views.
4. Point the training backend at it:

   ```ini
   ECOP_ENV=staging
   NEXT_PUBLIC_SUPABASE_URL=https://<staging-ref>.supabase.co
   SUPABASE_SERVICE_ROLE_KEY=<staging service-role key>
   STAGING_SUPABASE_URL=https://<staging-ref>.supabase.co
   PRODUCTION_SUPABASE_URL=https://<prod-ref>.supabase.co   # recommended
   ```

   `PRODUCTION_SUPABASE_URL` is optional but makes the startup refusal work
   without relying on the `STAGING_SUPABASE_URL` comparison alone.
5. Nothing changes in the frontend — the amber banner and the 403 message
   both come from the backend.

### What is still not copied

Production CCMS records are **not** copied: `scripts/refresh-training.sh`
moves the Postgres database and media only. The staging project starts with
the demo rows and accumulates whatever trainees create. That is deliberate —
real complaint text never leaves the municipal system.

### Verified

- `TrainingModeTests` cover: production allows, staging project allows, any
  other project blocks, every gateway write (complaint create/reply/escalate,
  service-request create) returns 403 when the staging project is absent.
- `manage.py test complaints service_requests accounts.tests.TrainingModeTests`
  — 52 tests green.

## 5. Docker / Ops Notes

- Add `media/` named volume to `web` service: `- media:/app/media` (uploads
  persist across rebuilds).
- For truly external storage later: swap in `django-storages` (S3) or keep the
  `external_url` field and host files on a separate nginx box — the model
  already supports both.
- `DEBUG=0` in production; serve media via nginx (`X-Accel-Redirect`) rather
  than Django.
- Seed: management command `seed_portal` creating groups (Councillors,
  TopManagement, Admin), sample categories/files, and a superuser.
- **CORS / hosts**: `ALLOWED_HOSTS` must include every hostname Apache forwards
  (`www.emalahleni.gov.za`, `emalahleni.gov.za`, `127.0.0.1`, `localhost`,
  `172.20.17.98`). `CORS_ALLOWED_ORIGINS` names the exact browser origins
  (`https://www.emalahleni.gov.za`, `http://172.20.17.98:3002`,
  `https://elmcop.netlify.app`, `https://councilportalv2-frontend.vercel.app`,
  `https://elmcop.vercel.app`) and `CORS_ALLOWED_ORIGIN_REGEXES` covers
  per-deploy Vercel preview hostnames (`https://<project>-<hash>-<team>.vercel.app`).
  `CSRF_TRUSTED_ORIGINS` mirrors the browser origins for session auth/admin.
- **One layout only**: `/ecop` is a redirect, not an app mount. If the portal is
  ever self-hosted again, set `FORCE_SCRIPT_NAME=/ecop` and add the `/ecop`
  proxies back to the vhost — do not mix both layouts in one deployment.
- **PM2**: `ecosystem.config.js` and `python/start_django.sh` are **gitignored**
  — every environment supplies its own. PM2 cannot execute script paths that
  contain spaces, which is why the launcher sits at a space-free path.
- **Password hashing / JWT**: `SECRET_KEY` shorter than 32 bytes triggers an
  `InsecureKeyLengthWarning` from PyJWT — set a longer key in production.

### Git repositories & branches

The project uses **two repositories**:

| Repository | Contents | Branches |
|---|---|---|
| [councilportalv2](https://github.com/Msaination/councilportalv2) | Django backend (`python/`), docs, and the frontend submodule pointer | `main`, `staging` |
| [councilportalv2-frontend](https://github.com/Msaination/councilportalv2-frontend) | Next.js UI (`frontend/`) | `main`, `staging` |

- `main` = production-ready; `staging` = pre-production integration.
- The parent repo pins an **exact frontend commit** through the submodule, so
  each parent branch defines its precise backend + UI deployment.
- Read the live pin with `git submodule status` — do not trust a hash written
  in this document; it goes stale on every frontend commit.
- Pushing a frontend commit does **not** move the parent pointer: you must
  `git add frontend && git commit` in the parent as a separate step.
- Deploy staging:
  `git clone --recurse-submodules -b staging https://github.com/Msaination/councilportalv2.git`
- Frontend change flow: commit/push on frontend `staging`, then `git add frontend`
  in the parent `staging` branch and commit the bumped pointer. Promote the same
  way into `main`.

---

## 6. External Integration — Municipality Complaint Management System

**Requirement (from project owner):** ward councillors log into the Council
Portal and see the complaints/statuses that belong to them, pulled from the
municipality's existing Complaint Management System (CMS).

- CMS location: `http://172.20.17.16:3000/dashboard` (LAN only)
- Verified: the CMS is a **Next.js** app (Turbopack build) — same family as
  the portal frontend, reachable server-to-server on the municipal LAN.
- Councillors currently have **separate logins** for each system today.

### 6.1 Integration options

| Option | How it works | When to use |
|---|---|---|
| **A. Server-to-server gateway (recommended)** | Portal user logs in once (portal JWT). Django calls the CMS API/database with a **service account**, filters by the councillor's identity, returns data to the portal. | Fastest path; CMS login untouched; all authorization decided in our trusted backend. |
| **B. True SSO (OIDC/OAuth)** — **DECIDED** | Shared IdP — **Authentik** (see §6.6). Both apps accept one credential issued by Authentik. | Chosen by the project owner for Phase 3. Still requires CMS to support OIDC login — see the §6.3 discovery gate. |
| **C. Shared user table / direct DB read** | Django reads the CMS database directly (ideally a read-only view). | Stopgap only — couples the systems at schema level; CMS updates can break us silently. |

**Avoid:** browser-side calls from the portal frontend straight to the CMS API
(needs CORS, duplicate token handling, and client-trustable filtering =
insecure).

### 6.2 Authentication workflow (Option A)

```
Councillor ──logs in once──▶ Portal (Next.js) ──JWT──▶ Django
                                                          │
                                        maps employee no. ─┤
                                        → CMS identity    │
                                                          ▼
                                              CMS API / DB (service
                                              account, LAN, server-to-server)
```

- Councillors keep **one credential** — the portal login. They never see CMS
  credentials; the browser never touches the CMS.
- Django ↔ CMS trust is a **service account / internal API key**, not user
  credentials.
- Identity mapping: portal **employee numbers** (unique `S`-prefixed, already
  in `UserProfile`) ↔ CMS user ID — a small mapping table in our Postgres.

### 6.3 Phased workflow

1. **Discovery (no code)** — *partially done 2026-11-12 (see §6.7 for
   results):* 
   - Does the CMS expose a REST/GraphQL API, or only a UI? (Probe `/api/*`.)
     → **No API found**: `/api`, `/api/complaints`, `/api/wards`,
     `/api/health` all 404; root redirects to `/login`.
   - Supabase identified as the CMS data backend: project ref
     `hnubeqlosizpsfbjblnr.supabase.co` (found in the served JS bundle).
   - **SSO gate (hard requirement):** does the CMS support OIDC login? If
     not, SSO becomes a feature request to the CMS developers and Phase 2
     (service-account gateway) remains the only path for Phase 3's goal.
   - How does it authenticate (own login, JWT, session cookie)?
   - How are complaints keyed to a councillor — ward number, user ID, name?
     → Assumed ward number (§6.7); **confirm the complaints table schema**
     (needs credentials or the Supabase dashboard — next discovery step).
   - Data needed: list, status, dates, ward. **Read-only first** — no write-back.
2. **Phase 2 — read-only dashboard (quick win)** — ✅ *implemented 2026-11-12*
   - **Live fetch** through Django's `complaints` app: Supabase PostgREST
     query with the CMS's service-role key (read from the CMS repo's
     `.env.local` — never duplicated, never sent to the browser).
   - Django endpoint `GET /api/complaints/` — resolves logged-in user →
     `UserProfile.ward` → `WHERE ward = 'Ward <n>'` server-side.
     503 = not configured, 502 = CMS unreachable, friendly payload when
     no ward is assigned.
   - Portal page **"My Complaints"** (`/dashboard/complaints`, sidebar
     item) — status badges, ward badge, refresh, empty/error states.
3. **Phase 3 — SSO with Authentik** (decided, see §6.6): deploy Authentik as
   the shared IdP on the municipal LAN; both the portal and the CMS
   authenticate against it. The §6.2 gateway is retained for complaint data.
4. **Phase 4 — write-back** (e.g. "escalate" from the portal): only after
   Phase 2 is stable. Start read-only; it halves the risk.

### 6.4 Caveats

- If the CMS has **no API**, fall back to (in order of preference): a small
  API added to the CMS → a read-only DB view → a scheduled sync (e.g. every
  15 min). A scheduled sync is usually the pragmatic middle ground.
- Both systems are on the `172.20.x.x` LAN — server-to-server calls are
  trivial and already isolated from the internet.
- Decide **freshness**: real-time vs. cached (15 min). For council dashboards
  caching is almost always fine and kinder to the CMS.
- Filtering by councillor must happen **server-side** (our backend), never in
  the browser.

### 6.5 Identity decision record (auth, user creation, data flow)

**Decision: the Council Portal is the system of record for councillor
identities. The CMS is a downstream consumer.**

| Question | Decision |
|---|---|
| Self-registration for councillors? | **No.** Admin creates the account (keeps employee numbers verified, no unknown accounts in a system holding council documents). Open registration would need an approval queue anyway = admin creation with extra steps. |
| Default access level | Existing model: authenticated access gated by capabilities/ACLs — viewing "my complaints" is ordinary member access, no special capability needed. |
| First-login password change | **Keep the current portal flow**: admin creates → forced password change on first login → councillor active. |
| Which system registers first? | **Council Portal.** It already owns the profile model (employee number, cell, email, avatar) and the creation workflow. The CMS is a point solution; point solutions don't own org-wide identities. |
| How does the CMS get councillor data (name, email, cell, employee no.)? | Provisioned **from** the portal — never manually re-entered in the CMS. Mechanism, per CMS capability: **(1)** push provisioning (Django → CMS API via service account), **(2)** pull sync (CMS/scheduled job fetches the roster from a portal admin endpoint), or **(3)** SSO claims from a shared IdP (Phase 3). |
| Who owns profile edits? | **Portal only.** CMS mirrors; changes propagate portal → CMS, never the reverse. |
| Passwords | **DECIDED (2026-11-11): Option A — the IdP owns credentials.** Authentik holds the real councillor password (MFA, lockout, policy live there); the portal's local password is a **break-glass** credential for superusers/emergency only, and is never pushed anywhere. Under Option A the CMS account exists only so complaint records have an owner; under SSO the CMS has no password of its own. |

**Rule of thumb:** register and edit in the Council Portal; every other
system subscribes.

**Implementation (2026-11-11):** push provisioning is live —

- `accounts/authentik.py::provision_user()` mirrors portal users into
  Authentik (find-by-username → PATCH/POST, idempotent, best-effort: a down
  broker never blocks portal operations).
- Hooks: superadmin user creation (sends the temp password, which the
  councillor replaces **in Authentik** on first SSO login) and profile
  identity edits (username/email).
- `manage.py provision_authentik_users [usernames...]` backfills everyone.
- JIT auto-create is **off** (`OIDC_CREATE_USER = False`): an Authentik-only
  account can never mint a portal account — provisioning only flows
  portal → Authentik, one direction.
- Service token: `AUTHENTIK_ADMIN_TOKEN` in the gitignored `authentik/.env`.

### 6.6 SSO decision — Authentik as the Identity Provider

**Decision (2026-11-10): the project will use Authentik as the dedicated IdP
for Phase 3 SSO.**

```mermaid
flowchart TD
    C[Councillor / Staff] -->|one login| A[Authentik IdP :9443]
    A -->|OIDC token| P[Council Portal<br/>Next.js + Django]
    A -->|OIDC token| X[Complaint System :3000]
    P -->|service account| X
```

- **Flow:** portal (or CMS) redirects to Authentik → user logs in once →
  Authentik issues an OIDC token with claims (name, email, employee number,
  roles) → each app validates the token server-side. No password ever
  reaches the applications; the browser only ferries redirects.
- **Profile data** arrives in the token claims at each login — no identity
  sync jobs needed; profile edits in the portal are reflected on next login.
- **Why Authentik:** Docker-native (fits the existing compose stack), user
  federation back to Django (portal stays the creation point per §6.5), MFA /
  password policy / lockout in one place, fully self-hosted on the municipal
  LAN (no data leaves the network).
- **Roles are unchanged:** Authentik is the *login broker*, not the source of
  truth. Accounts are still created in the Council Portal (§6.5) and
  federated to Authentik; the §6.1 Option A gateway still carries complaint
  *data* — SSO answers "who is this?", the gateway answers "which data may
  they see?".
- **Sequencing:** portal integration with Authentik first; CMS integration
  only after the §6.3 discovery gate confirms the CMS supports OIDC.
- **Phase 2 is still required** regardless — the gateway is needed for
  complaint data either way.

**Status (2026-11-25): SSO is currently DISABLED — deferred, not removed.**

The integration code is complete and dormant; nothing was deleted, because
re-enabling is cheaper than re-implementing and the §6.6 decision still stands.

| Piece | State |
|---|---|
| `accounts/authentik.py`, `oidc.py`, `oidc_views.py` | Present, wired into `AUTHENTICATION_BACKENDS` |
| Provisioning signal | No-ops when `AUTHENTIK_ADMIN_TOKEN` is absent (logs a skip) |
| `OIDC_ISSUER` / `OIDC_CLIENT_ID` | Empty → OIDC endpoints resolve to `''` |
| Login page SSO button | **Hidden** unless the backend reports it configured |
| Authentik container | May be stopped — that is the free "off switch" |

Discovery endpoint (public, unauthenticated):

```
GET /api/auth/config/   →   {"sso_enabled": false, "sso_login_url": null}
```

`sso_enabled` requires **both** `OIDC_ISSUER` and `OIDC_CLIENT_ID`; a
half-configured provider counts as disabled, because an issuer without a client
id builds a redirect that fails at the IdP.

**To re-enable** — set the two env vars and restart Django. No frontend
rebuild, no code change; a `NEXT_PUBLIC_*` flag was deliberately avoided
because those are baked in at build time:

```bash
OIDC_ISSUER=http://localhost:9080/application/o/council-portal/
OIDC_CLIENT_ID=<client-id>
# then
python manage.py provision_authentik_users
```

**Why defer:** no CMS OIDC support is confirmed yet (§6.3 hard gate), and the
portal's own password auth plus forced first-login change is sufficient for
onboarding the gazetted roster today.

### 6.7 Complaints ↔ councillor association — ward is the join key

**Question (2026-11-12):** complaints must be associated with their ward
and ward councillor, but councillors don't exist as rows in Supabase (CMS's
DB). How are they linked — and does SSO solve it?

**Decision: SSO is not the link. The WARD is.** SSO answers *"who is this
person?"* (Authentik token); it does not create durable relationships
between rows in two databases — its claims exist only for the login session.
The association is a data join performed server-side:

```
Council Portal (source of truth)        Supabase / CMS (source of truth)
┌──────────────────────────┐            ┌───────────────────────────┐
│ UserProfile              │   join on  │ Complaint                 │
 │  ward: 12        ◄──────┼────────────┼─ ward: 12                 │
 │  employee_no: S12345    │            │  status: open             │
 └──────────────────────────┘            └───────────────────────────┘
        no councillor row needed in Supabase
```

**Flow:** councillor registered in portal (incl. ward) → logs in (SSO or
password) → Django gateway resolves JWT → `profile.ward` → queries Supabase
`WHERE ward = <their ward>` **server-side** → returns only their complaints.
SSO's role is limited to making the *person* claiming that ward trustworthy.

**Implementation status (2026-11-12):** *(discovery + Phase 2 gateway live)*

- `UserProfile.ward` added (`PositiveSmallIntegerField`, migration
  `accounts.0006`) — admin-assigned like `employee_number`, never
  self-service (read-only on `/api/profile/`, editable via
  `/api/access/users/` under the same `edit_employee_numbers` gate).
  Exposed in Django admin (list + filter).
- Discovery **complete**: the ignored local CMS reference directory (`CMS/`)
  has no REST API of its own; complaint data lives in Supabase and credentials
  are configured through `python/.env` or server environment variables.
  Live `complaints` columns include `reference_number`, `title`, `ward_number`,
  `issue_type`, `assigned_department`, `location_address`, `description`,
  `priority`, `status`, `created_at`, and `received_via`.
- **Ward format (live-verified):** `ward_number` is text containing the bare
  number (for example `"12"`), matching `UserProfile.ward`.
- Live statuses: `Received, New, Assigned, In Progress, Completed`
  (+ `Escalated, Resolved` in the CMS's own status list). 19 complaints
  across 10 wards at time of writing.
- **Phase 2 gateway live:** `python/complaints/` (client + endpoint +
  tests), sidebar item, `/dashboard/complaints` page. Verified end-to-end:
  ward 12 → 2 real rows; service-role key never appears in responses
  (asserted in tests and against the live API).
- Remaining: set councillors' wards via `/dashboard/access`, then (later)
  optional write-back per §6.3 Phase 4.

**Service requests (2026-12-02):** councillors can create ward-scoped municipal service requests through `/dashboard/service-requests`.

- Subject, directorate, department, description, service address, required date and attachments are submitted through Django.
- Django stamps `ward_number`, councillor identity, username and phone before writing to Supabase.
- `public.service_requests` stores the request and current lifecycle status.
- `public.service_request_attachments` records private bucket attachments.
- `public.service_request_messages` stores councillor, agent and system chat messages.
- `public.service_request_status_history` records status transitions and audit notes.
- Supported statuses are `submitted`, `assigned`, `in_progress`, `pending_information`, `completed`, `closed`, `cancelled` and `rejected`.
- The frontend provides a status timeline, attachment list, chat thread and 20-second refresh while a request is open.

**Reply thread (2026-11-24):** each complaint can expand into its chat history
from Supabase's `report_replies` table.

- `client.py::fetch_replies_for_complaint()` — `complaint_id=eq.<id>`,
  ordered `created_at.asc`.
- Exposed as `GET /api/complaints/<id>/replies/` via a `@action` on a
  `ComplaintViewSet` registered with a `DefaultRouter`. A plain `path()` will
  **not** serve this route.
- Replies carry `created_at`, `body`, `from_staff`; the UI renders staff
  messages right-aligned with primary branding and others left-aligned.
- ⚠ `author_name` currently resolves to `Staff` / `User` — the CMS does not
  expose a per-reply author name in the current `select`. Real names require
  resolving the reply's user relation (see open item below).
- Open: confirm the correct PostgREST syntax for nesting the user relation;
  `user(full_name)` was rejected with a 400, so the current query ships without
  it.

**Never:** browser → Supabase direct (breaks §6.1/§6.4 — credentials and
filtering would be client-side).

---

## 7. Meeting Archive — planned feature

**Goal:** every meeting keeps its documents forever, reachable from the meeting
itself. Not implemented yet; this section is the agreed design.

### 7.1 Concept

An archive folder **is a `Category`** — no new content model. One extra FK on
`Meeting` ties the two together, and everything downstream (upload, preview,
download logging, `total_file_count`, ACL, share links) already works.

```
Archive/
  2026/
    2026-11-26-first-council/      ← Category, slug mtg-6-first-council
      Agenda.pdf  Minutes.pdf  Annexure A.pdf
    2026-11-30-mpac/
  2027/
```

### 7.2 Data model

```python
# documents/models.py — Category
is_archive  = models.BooleanField(default=False)   # marks the subtree as sealed
archived_at = models.DateTimeField(null=True, blank=True)

# calendar_app/models.py — Meeting
archive_category = models.ForeignKey(
    'documents.Category', null=True, blank=True,
    on_delete=models.SET_NULL,          # deleting a meeting keeps the archive
    related_name='archived_meetings',
)
```

**Do not reuse `Meeting.category`.** That field already means "related
resource" and is rendered by `meetingHref()` as the "Open X" link. Overloading
it would make one link mean two different things over time.

Slug rule: `mtg-<meeting_id>-<title-slug>`. `Category.slug` is globally unique,
so embedding the id prevents collisions between same-titled meetings.

### 7.3 Lifecycle

Documents stay in the meeting's normal committee folder (COUNCIL, MAYORAL,
MPAC, …) while the meeting is upcoming. Their pack moves into the per-meeting
archive folder **24 hours after** `COALESCE(ends_at, starts_at)`, and that
folder is sealed in the same step. This keeps agendas and annexures visible
where members expect them before the meeting, and locked afterwards.

**Trigger:** lazy on calendar list/detail requests, plus the idempotent
`archive_meeting()` helper. "Due" uses `COALESCE(ends_at, starts_at) + 24h`
because `ends_at` is nullable — `starts_at` alone would archive a meeting in
progress.

### 7.4 Permanence guards

1. **Block category deletion** — refuse `destroy` when `category.is_archive`
   (plus a `pre_delete` signal as a second layer).
2. **Block file mutation** in sealed folders — `destroy`, `replace`,
   `bulk_delete` must all refuse.
3. **Copy the meeting's ACL at creation** — mirror `Meeting.team` →
   `Category.team` and `Meeting.groups` → `Category.access_groups`. Without
   this, confidential annexures leak to anyone who can browse Archives.
   *Ship this in the same commit as folder creation, never later.*
4. **Default `is_shareable = False`** for archived confidential material.
5. **Audit** — `UploadLog`/`DownloadLog` exist; a deletion log is still needed.
6. **Durability** — the media volume survives restarts, not host loss. True
   immutability needs S3 + versioning/object-lock (a separate phase).

### 7.5 Surfacing in the UI

- Serializer adds `archive_slug` and `archived_at`.
- Day-detail page shows a distinct action — `Archive · 4 files →` with an
  archive icon — separate from the existing `Open <document>` link.
- Future meetings may show the same folder labelled `Meeting folder`
  (pre-meeting docs), or hide it until sealed.
- Requires a **separate `archiveHref()` helper** in `lib/meetings.ts`; reusing
  `meetingHref()` would render two links pointing at different folders.

### 7.6 Browse entry point

Sidebar **Archive** item → `/dashboard/collections/meeting-archive`, or a
dedicated Archived-meetings page grouped by year.

Keep the archive root **out of the normal Resources listing** (`is_archive`
filter in `CategoryViewSet.list`) so it doesn't clutter LIBRARY/COUNCIL/MPAC —
but keep it **published**, because unpublished categories fail `can_view` and
direct links would 404.

### 7.7 Backfill

`manage.py backfill_meeting_archives [--dry-run]` — walk meetings where
`COALESCE(ends_at, starts_at) < now()` and `archive_category IS NULL`, create
the year bucket + folder with copied ACL, optionally move the meeting's existing
`file`. Idempotent, so it doubles as the cron entry point if the scheduled
trigger is chosen later.

### 7.8 Phasing

| Phase | Scope |
|---|---|
| **v1** | `archive_category` + `is_archive`, archive after the 24-hour staging window, archive link on past meetings, deletion guards, ACL copy |
| **v2** | Year-bucket auto-creation, backfill command, Archive browsing page |
| **v3** | Sealed read-only enforcement, deletion audit log |
| **v4** | S3 + versioning/object-lock for genuine immutability |

### 7.9 Open decisions

1. Pre-meeting docs? (yes → eager creation; no → scheduled seal)
2. One archive per meeting, or one per date?
3. Who may write into an unsealed folder — staff only, or attendees too?
4. Sealing by time (`ends_at` passed) or explicit staff action? Time-based can
   seal a postponed meeting.
5. Do archived files *move* or *copy* into the folder? Moving breaks existing
   links to the original asset page.

---

## 8. Immediate Next Steps

### Completed — 4 December 2026

- **Hosted frontend cutover**: Next.js runs on Vercel at `https://elmcop.vercel.app`; Apache's `/ecop` now 302-redirects there (path and query preserved) and the on-prem `:3002` server is retired.
- **API relocation**: Django is served at the site root (`/api`, `/admin`, `/media`, `/static`) with `FORCE_SCRIPT_NAME` empty; the Apache vhost was rewritten and validated.
- **Service Requests module**: `service_requests` Django app + Supabase tables (requests, messages, attachments, status history), ward-scoped endpoints and chat UI; 47 complaints + service-request tests passing.
- **CORS / preview support**: exact origins plus `CORS_ALLOWED_ORIGIN_REGEXES` for Vercel preview hostnames; CSRF trusted origins aligned.
- **Bug fixes**: complaint replies select `author_name` (the invalid `user.full_name` embed caused 502); dashboard "Unfiled documents" links to `/dashboard/assets` (frontend commit `9659dcd`, awaiting push/deploy).

### Priorities

1. **Publish the frontend fix** — push `frontend/main` (`9659dcd`), let Vercel redeploy, then bump the parent submodule pointer.
2. **Name an audience for the unscoped library folders** — `libray` and
   `councillors-pack` (17 documents) name no committee, group or user, so under
   deny-by-default they are closed to every councillor. Either give `libray` the
   `COUNCIL` team or add the `Councillors` group:
   ```python
   Category.objects.get(slug='libray').access_groups.add(
       Group.objects.get(name='Councillors'))
   ```
3. **Decide whether committee nesting should widen access** — currently
   membership of COUNCIL does not open SECTION 79's documents. Widening it is a
   change in `_can_view`, not in the hierarchy itself.
4. **Meeting Archive v1** — implement §7 (fields, folder creation, ACL copy, link, guards).
5. **Production Docker** — fix the frontend image build (pnpm build-script approval) and run `docker compose up -d --build`.
6. **CI/CD** — GitHub Actions running `python manage.py test` and the Next.js build.
7. **S3 storage** — swap local media for `django-storages` + `boto3` when needed (also unblocks §7.4.6).
8. **Complaints write-back** — optional, per §6.3 Phase 4.
9. **Deferred:** SSO re-enablement (§6.6, waiting on CMS OIDC support) and
   real reply author names in the complaint thread (`author_name` now resolves,
   but the CMS stores only the name it was given).

### Known gaps

| Gap | Impact | Notes |
|---|---|---|
| Councillor emails absent | No password-reset email possible | Join against an HR roster on `full_name` (only a few have addresses today) |
| 35 PR councillors have `ward = NULL` | They see **no** complaints | Correct per §6.7 — complaints key on ward |
| `author_name` in replies | Shows `Staff` / `User`, not a real name | CMS `select` exposes no author |
| Frontend password constant | Mirrors `BOOTSTRAP_PASSWORD` in `accounts/passwords.py` | Backend is authoritative; keep in sync |
| Impersonation is unaudited | No record of who viewed the portal as whom | Request log only — add `ImpersonationLog` before routine use |
| Avatars are git-ignored | `python/media/avatars/` is in `.gitignore`, so photos do not deploy | Run `manage.py import_avatars` on the server, or un-ignore the folder |
| Group category is descriptive only | Filters/tidies the roster; grants nothing | Access is still capabilities + ACL + ward |
| Backfill placeholders | Sequential and guessable (`0820000011` = user 11) | Dev/staging only — replace with real numbers |
| `libray` / `councillors-pack` closed | 17 documents unreachable by councillors | Deny-by-default consequence — needs an audience named (§8.1) |
| Reassigned branch keeps no trace | No audit of who moved SECTION 79 / Handover to SECTION 80 | Django admin `LogEntry` only; a proper audit log is future work |
| Hosted build lags `frontend/main` | Live "Unfiled documents" tile 404s until commit `9659dcd` is pushed and Vercel redeploys | Fix committed 4 Dec 2026; push pending |
| Service requests depend on Supabase schema | API returns 503/404 if the `service_requests*` tables or credentials are missing | Migration committed at `supabase/migrations/202612020001_create_service_requests.sql` |
