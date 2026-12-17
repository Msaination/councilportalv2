-- ─── anonymise-training.sql ─────────────────────────────────────────────────
-- Applied to the freshly restored SCRATCH database before it is swapped in.
-- Training staff still need realistic shapes (40 wards, 70 councillors, real
-- document trees), but not residents' or staff personal data.
--
-- Idempotent and safe to run repeatedly. It never deletes rows: referral to
-- support depends on the history being present.
--
BEGIN;

-- Staff and councillor contact details.
UPDATE auth_user
   SET email = 'user' || id || '@example.invalid'
 WHERE email IS NOT NULL AND email <> '';

-- Mobile numbers become obviously fake; employee numbers stay, because they
-- are the human-readable identifier staff practise looking up.
UPDATE accounts_userprofile
   SET cell_number = '082000' || lpad((id % 10000)::text, 4, '0');

-- Passwords: keep the same bootstrap credential so the printed trainee guide
-- still works. Everybody must change it on first login anyway.
UPDATE accounts_userprofile SET must_change_password = TRUE;

-- Meeting and document uploader names are not stored as free text; nothing to
-- scrub there. Complaint caller names live in the CCMS, which training cannot
-- write to, so the training copy holds no complaint PII at all.

COMMIT;
