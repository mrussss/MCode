# MCode Runtime

MCode runs on Python 3.15. The local My-Pi-Agent reference was inspected at
`f7644f6c30504c533b856dc7abdee053556a00ef`.

The Session contract uses UUIDs for records and history entries, parent links
for history paths, and versioned JSONL records. The Core interfaces accept
an awaited message commit with a sequence number and a separate model-view
preparation callback. Harness supplies the run identity and binds both
callbacks to the active Session.

The history tree replays records in log order. Each branch has its own head.
Fork shares the ancestor entries, and rewind creates and activates a branch
in one record. Duplicate IDs and invalid links stop replay.

Session logs live under `~/.mcode/sessions`. A writable open holds the file
lock until close, and read-only opens take a snapshot. Each append is flushed
and synced. A malformed final line is preserved in a sibling `.corrupt` file
and recorded by a recovery marker. Open also marks orphaned runs interrupted.
Version 1 is the only supported schema. Future migrations must use a backup
and an explicit conversion step.
