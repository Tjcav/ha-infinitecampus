# Portal data and history

This fork keeps the existing login/session recovery and 15-minute polling. It
does not require an AI-controlled browser to collect data.

## Latest data

Existing Assignments, Missing Assignments and Failed Assignments keep their
current-term meanings. Normalized assignment rows now include `comments`,
`feedback`, `score_modified_at`, `assignment_id` and `dropped` when returned by
Campus. Null means the source did not return that field.

New sensors per student:

| Sensor | State and attributes |
| --- | --- |
| All Assignments | Count plus normalized assignments from every term returned by listView; no current-term filter |
| Recent Grade Updates | Assignments scored/modified since 14 parent-local calendar days ago, including source modification timestamps |
| Portal Inbox | Account-wide message index: subject, sender, student/course label, flags, and source message ID |
| Portal Announcements | Account-wide notice text and dates when returned in the recognized fields |
| Portal Documents | Report/document metadata and source links; not downloaded PDF contents |
| School Data History | Number of retained student change events; last 10 events, student ID, storage health, and collection statuses |

Inbox and announcements are **account-wide** and fetched once each per poll,
then exposed on both student devices for discoverability. They must not be counted
twice or automatically attributed to the student whose device is being viewed.
History stores them once under `account/`.

Optional sources report `ok`, `disabled`, `unsupported`, or `error`, along with a
check time. Empty successful sources have state 0; unsuccessful sources have an
unknown state, never a reassuring zero. HTTP 404/405/501 mean unsupported for that
endpoint, not proof that the district disabled the feature. Explicit district
displayOptions flags distinguish disabled modules. Authentication rejection
continues to trigger HA's existing reauthentication flow.

The API requests follow the public endpoint descriptions and field contracts in
[infinitecampus-mcp](https://github.com/chrischall/infinitecampus-mcp), independently
implemented here in Python. That project is an MCP client, not an HA integration.

## Persistent history

HA Recorder retains sensor states for numeric trends according to **your HA
Recorder settings**. This fork does not change its retention configuration.
Large new list attributes are excluded from Recorder; Recorder is not the
authoritative assignment/comment history.

The integration additionally maintains a private, atomically written HA Store:

`<HA config>/.storage/infinitecampus_history.<config-entry-id>`

It contains latest successful assignment, course-grade, message-index,
announcement, and document-index collections plus structured field changes.
Credentials, login requests, session cookies and tokens are never included.
Full message text is stored only when explicitly requested through get_message.

- First collection: `baseline`, not a claim that every old issue is new.
- Later collections: `added`, `changed`, or `no_longer_returned`.
- Changes include previous/new values and an observation time.
- Unchanged polls update freshness without creating change events.
- Failed/disabled optional sources preserve their last successful stored records.
- Disappearing records are not inferred to be completed assignments.
- A source `score_modified_at` is the teacher/system edit timestamp; an
  `observed_at` is when this integration saw it. Neither proves the exact time an
  assignment first became missing.

The rolling retention is **400 days and at most 10,000 events per config entry**,
whichever bound is reached first. `pruned_events` reports discarded events.
Latest successful collections remain available independently of event retention.
Back up the `.storage` file with your HA configuration; deleting/recreating an
entry changes its ID and does not automatically migrate the old history file.
The file is private to the HA host account, not application-level encrypted.

Source assignment IDs are preferred. If absent, matching uses course, section,
title, assigned date and term IDs; a due date is used when assigned date is
missing. Ambiguous duplicates are preserved, but a renamed/rescheduled item
without a source ID may appear as removed/added instead of changed.

## Query without contacting Campus

The response-only `infinitecampus.get_history` action reads the saved in-memory
history, loaded from HA Store after restart. The integration must be loaded.
No login or network call happens for this action.

```yaml
action: infinitecampus.get_history
data:
  student_id: 101 # replace with the ID from School Data History
  since: '2026-01-01T00:00:00Z'
  limit: 100
response_variable: school_changes
```

Omit student_id to include all students and account-wide communications. A
student filter excludes account-wide records to avoid mistaken attribution.
The result includes newest-first `events`, `total_events`, `has_more`, bounds,
`pruned_events`, `storage_available` and `last_observed_at`. Limit is 1–500.
Specify `config_entry_id` if more than one Campus account is loaded.

An external collector/AI can read current entities and call this action using an
authenticated HA API connection. No public endpoint, new credential, or Hub write
is created by this fork. Existing tools may need to expose response actions;
installing this code does not automatically add new ChatGPT tools.

## Open a full inbox message on demand

```yaml
action: infinitecampus.get_message
data:
  message_id: '301' # replace with a messageID from Portal Inbox
response_variable: school_message
```

This action contacts Campus and **may mark the message read**. Background polling
does not open bodies. Only a message in the currently collected inbox is accepted;
callers cannot supply arbitrary URLs. Authenticated requests are restricted to the
same-origin message-view endpoint and never follow redirects to another host.
The response is plain text, marked as untrusted teacher-authored data. It does not
render HTML, run scripts, fetch external images, acknowledge documents, or send
messages. A maximum 1 MiB HTML response is accepted; at most 65,536 plain-text
characters are returned/stored, with `truncated` indicating omitted text.

## Coverage still requiring live validation

Synthetic tests verify normalization, error handling, query responses and
persistence behavior. They do **not** prove all district endpoints are enabled,
that every document category appears in the report index, or that every optional
source has been tested in a live parent account. In particular:

- PDFs, full 504/special-education plan contents, and signed forms are not extracted.
- Classroom curriculum/resources and every other portal section are not covered.
- Message body retrieval is on demand, not a background archive of every body.
- History starts at installation; it cannot reconstruct changes before then.
- Existing saved reports/Hub history are not automatically imported or rewritten.

Before switching a report collector to these new sources, install the fork,
verify actual student records and comments against the portal, inspect source
statuses and storage health, restart HA, and confirm history survives.

## Development checks

Use Python 3.13, install `requirements-test.txt`, then run `python -m pytest -q`.
Tests use invented records only. No live credentials or session data are needed.
