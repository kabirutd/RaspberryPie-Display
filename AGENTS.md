# TV export release workflow

The normal release path is dev first, then production. This is the user's explicit
preference for this project.

- Update the actual dev export notebook, pipeline, and environment configuration.
- Keep the dev schedule disabled. Run the actual dev pipeline manually against an
  isolated validation output folder and verify every configured PNG and freshness
  check. Preserve the last-good output batch.
- Freeze the tested dev definitions/configuration. Promote those exact artifacts
  to production with explicit environment, storage, notebook, and report mappings.
  If dev changes after testing, test it again before promotion.
- Back up target definitions/configuration, verify production read-back, and run
  an isolated production acceptance test. Preserve the approved production daily
  schedule and bounded stale-data retry policy.
- Record code/configuration hashes, pipeline run IDs, validation results, and
  environment differences privately. Update the shareable HTML release notes.
- Do not make a production-first hotfix unless the user explicitly authorizes that
  exception; record it and bring dev back into alignment afterward.
- Promotion does not remove user identity dependencies. Check the actual activity
  connection, notebook authentication, and schedule ownership. Do not claim a
  non-personal execution identity is in place without verifying it. Treat identity
  changes and access grants as a separate approved change.
- Keep the existing production semantic models and DW_Gold unchanged unless a
  separate requested change explicitly includes them.
