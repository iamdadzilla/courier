# Changelog

All notable changes to Courier are documented here. Format loosely based on
[Keep a Changelog](https://keepachangelog.com/); versioning follows SemVer.

## [0.2.0] — 2026-04-16

### Added
- **Attachment support**
  - `Attachment` dataclass + `Email.attachments` list, populated from
    JMAP `bodyStructure` walk.
  - `JMAPClient.download_blob()` and `upload_blob()` using the session's
    `downloadUrl` / `uploadUrl` templates (RFC 8620 §6.2).
  - `create_draft()` / `send_email()` accept attachments — `send_email`
    takes `attachment_paths` and handles upload.
  - MCP tools `email_attachments` (list) and `email_attachment_save`
    (download to local path). `email_send` gains optional `attachment_paths`.
  - CLI `courier attachments <email_id>` and `courier download <email_id> <dest>`.
  - `courier read` now shows attachment list in the header.

- **Calendar invite MIME detection**
  - `Email.has_calendar_invite` populated by walking `bodyStructure` for
    `text/calendar` parts.
  - New triage guard `requires_calendar_invite`.
  - Default rule `calendar-invite-mime` (actionable, confidence 0.95).

- **Calendar event deduplication** across calendars via `(uid, recurrence_id)`.

- **All-day event support** in `create_event` + `calendar_create` MCP tool.
  All-day events emit `VALUE=DATE` per RFC 5545 §3.6.1.

### Changed
- `free_busy` gains `working_hours` and `working_days` parameters; gaps are
  split at day boundaries and trimmed to the working window when set.
- `courier free` defaults to Mon–Fri 09:00–17:00 local; flags `--all-hours`,
  `--start-hour`, `--end-hour` added.
- `courier free` CLI shows end date when a slot crosses midnight (previously
  displayed only the end time, which hid the date and looked wrong).

### Fixed
- `free_busy` previously reported multi-day 24/7 gaps (e.g. a 77-hour
  Friday-evening-through-Monday-morning slot) when there were no meetings
  over a weekend. These are now properly constrained and split by day.

## [0.1.0] — 2026-04-13

- Initial release. JMAP email client, CalDAV calendar client, rule-based
  triage, MCP server, CLI. Fastmail-only.
