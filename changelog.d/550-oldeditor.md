**An old schedule editor no longer replaces a newer change.** The editor and the schedule list send the revision
they show, with an edit, a pause, a resume and a delete. The worker checks it inside the write transaction: when
the schedule changed since, the change is refused, the draft stays in the editor, and the page asks you to open
the changed schedule again.
