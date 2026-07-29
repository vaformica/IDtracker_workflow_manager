# R5: Thin Mac GUI Prototype

This GUI uses SSH to call the deployed R4 JSON interface. It never opens the
Firebird SQLite database from the Mac.

Launch from the repository:

```bash
deployment/testing/open_r5_test_gui.sh
```

The queue has permanently visible horizontal and vertical scrollbars. The
lower diagnostic panel logs commands, stdout, stderr, timestamps, and errors;
use **Copy diagnostic log** or **Save diagnostic log…** when reporting a
problem.

Only actions valid for the selected state are enabled. Incorporation remains
limited by R3 to a copied test dataset beneath the isolated Firebird root.

## Rapid review cache

Review PDFs are cached by their Firebird-authoritative SHA-256 under:

```text
~/Library/Caches/IDtrackerWorkflowManager/reviews/
```

The next five reviewable PDFs are downloaded and verified in the background.
Opening a cached review requires no new transfer. After an approval or
rejection, the GUI selects and opens the next verified target automatically.
The queue shows whether each PDF is cached.
