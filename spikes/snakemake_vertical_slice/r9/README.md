# R9 discovery and setup GUI

This focused Mac interface operates only through SSH against the isolated
Firebird test backend. It presents the central copied video folders as a
searchable, sortable queue and keeps setup review in one screen.

It can:

- recursively scan administrator-approved video and TOML roots;
- show MP4 and AVI files without relying on creation timestamps for identity;
- display a hash-verified Firebird-generated still;
- review the BA A1-D5 or fight A1-C4 occupied-cell grid;
- show TOMLs whose filename or contents reference the selected video;
- keep video/cell review and TOML review in separate tabs;
- sort both video and TOML tables by clicking any column heading;
- open the original still in an in-app viewer with zoom buttons, mouse-wheel
  zoom, click-drag panning, and visible horizontal/vertical scrollbars;
- require explicit selection before approving suggested cell/TOML matches;
- preserve raw videos and source TOMLs unchanged.

Run from the repository root while connected to the VPN:

```bash
deployment/testing/open_r9_test_gui.sh
```

The launcher is intentionally fixed to the isolated
`IDtracker_workflow_manager_testing` backend. It is not a production launcher.
