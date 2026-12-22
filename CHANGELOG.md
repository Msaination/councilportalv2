# ECoP — Change Log

Significant changes to the Emalahleni Council Portal, newest first.
Technical detail lives in [PORTAL_PLAN.md](./PORTAL_PLAN.md); councillor-facing
instructions live in [ECOP_Councillor_User_Manual.md](./ECOP_Councillor_User_Manual.md).

---

## December 2026

### 17 December — Training CCMS (complaint write flows)

- Training mode can now practise the **complaint write flows** — log, reply
  and escalate — against a separate Supabase project (`ecop-staging`).
  Service requests work the same way. The live CCMS is never touched.
- New migration
  [`202612170001_create_staging_ccms_schema.sql`](./supabase/migrations/202612170001_create_staging_ccms_schema.sql)
  creates `complaints`, `report_replies` and the `complaint-images` bucket for
  the staging project; idempotent and safe on an existing CMS schema.
- New seed script
  [`seed_demo_complaints.sql`](./supabase/training/seed_demo_complaints.sql)
  adds 3 demo complaints per ward (108 total), including one old enough to
  escalate.
- The write guard now follows the configured project rather than the mode
  alone: training writes are allowed **only** when `SUPABASE_URL` equals
  `STAGING_SUPABASE_URL`. A training host pointed anywhere else is refused at
  startup (`ImproperlyConfigured`) and again with a 403 at write time.
- Documented the setup in [PORTAL_PLAN.md](./PORTAL_PLAN.md) §4b.

### 13 December — Performance, roster and administration

**Performance (stress-test response)**

- Diagnosed and fixed the `/dashboard` slowdown under load: the category-tree
  call ran **more than 9,000 SQL queries** per councillor page load. A new
  `ACLResolver` answers the same ACL questions from one preloaded set of rows,
  and the tree is now **10 queries**, constant for any user or tree size.
- Serializer output verified byte-for-byte identical to the previous version
  for admin, ward and PR councillor accounts; full `documents` test suite green.
- The dashboard no longer resolves the session three times: the layout consumes
  the provider's session and the dashboard reads capabilities from it.
- A failed document-health request no longer blanks the dashboard.

**User administration**

- Access Control gained a **Photo column** (councillor avatars), a **Group**
  column and a **Ward** column with sorting.
- **Roster grouping** (`group_category`): Mayor, Speaker, Chief Whip, MMC, MPAC,
  Ward Councillor, PR Councillor, Executive Director, Manager, Official,
  Technical Support, Other. Descriptive only — it grants no access. Editable per
  row in Access Control and in Django admin (column, filter, editable cell and a
  "Roster profile" inline on the User page).
- **Usernames** can only be changed by an access manager (Access Control pencil
  or Django admin). Self-service profile edits ignore the username.
- **Ward assignment** is a dropdown of Wards 1–36; the row explains which
  CCMS and service-request records the ward unlocks.
- **Ward switching**: a new `accounts.switch_wards` capability (allowed/denied
  in Access Control). Granted users get a "Working ward" selector in the top bar
  and can choose which ward their complaints and service requests are scoped to;
  everyone else stays pinned to their own ward. Enforced server-side.
- **Sign in as another user** (superadmin support tool): a Switch button per
  user, plus an amber "Viewing the portal as X — Return to admin" bar. Other
  superadmins cannot be targeted; impersonation itself is not yet audited.

**Onboarding and passwords**

- The bootstrap password is `@elm2026`, defined once in
  `python/accounts/passwords.py`.
- Onboarding users change password **without typing the current one** and are
  held to an 8-character minimum; the form shows a live strength bar and
  requirement checklist while typing. Established users still need their current
  password and the full policy.
- Existing users flagged "password change pending" were reset to the bootstrap
  password; the 70+ onboarding accounts were confirmed working.
- Password fields have darker borders and a high-contrast eye toggle.

**Councillors and documents**

- 71 councillor photos imported as avatars (`manage.py import_avatars`), matched
  to the roster spreadsheet by photo number.
- Every user is a member of COUNCIL (`manage.py ensure_council_membership`),
  76 members.
- The councillor importer sets `ward_councillor` / `pr_councillor` from the
  MP312 `representation` column; the existing 71 councillors were backfilled
  (36 ward, 35 PR).
- Committee members table shows **photos** (click to enlarge) and **email**,
  sortable by surname and ward.
- Meeting pages show attachment **posters and images in full**; staff can
  **remove or replace** a wrong attachment from the Attach files panel.
- A **Notices** folder was created under LIBRARY for poster notices and internal
  communications.

**Dates and presentation**

- All full dates now render day/month/year (dd/mm/yyyy).
- The Upcoming card shows only genuinely upcoming meetings.
- User lists (Access and Committee) sort by clickable column headers.

**Operations**

- `TIME_ZONE` set to `Africa/Johannesburg`.
- SMTP mail relay configured through `DJANGO_EMAIL_*` environment variables,
  with the console backend as the development fallback.
- Secure-cookie / SSL-redirect flags for production; Django can be served under
  Waitress.
- Production-hardening commit brought in from the `running-db64607` branch and
  merged.

### 17 December — Training environment

- **Separate deployment for staff practice**, not a mode inside the live portal:
  `main → staging` fast-forward, a second Vercel project and a second Django
  host with its own database and media (§4a of PORTAL_PLAN).
- **Safety rails:** `ECOP_ENV` (production by default), a gateway write guard
  that refuses complaint/service-request writes with 403 while training, and an
  amber `TRAINING ENVIRONMENT` band on every page.
- **`scripts/refresh-training.sh`** copies production data into training through
  a verified scratch database, with six interlocks and a dry run by default;
  plus anonymisation SQL and a nightly cron entry.
- **Scoped (not built):** a CCMS staging schema so trainees can also practise
  logging and replying to complaints (§4b of PORTAL_PLAN).

### Earlier in December

- Admin ward-capability overrides; ward-bound capabilities disabled without a
  ward.
- Access page capability editing restricted to access managers; meeting archive
  navigation organised in the sidebar.

---

## How to deploy a change from this log

1. `pip install -r python/requirements.txt` (backend dependencies).
2. `python manage.py migrate` (only when the notes say a migration is needed).
3. Run any data commands listed with the change (e.g. `import_avatars`,
   `ensure_council_membership`).
4. Deploy the Django backend and the `frontend` repository **together** — the
   two halves of API behaviour (password rules, ward switching) are coupled.
