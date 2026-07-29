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
