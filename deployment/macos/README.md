# macOS Application Bundle

Create an isolated release-build environment and build the current application
from the repository root:

```bash
python3 -m venv venv-mac
venv-mac/bin/python -m pip install \
  -r deployment/macos/requirements-build.txt
venv-mac/bin/python deployment/macos/build_app.py
```

This creates the distributable archive:

```text
dist/IDtracker Workflow Manager.zip
```

The archive contains `IDtracker Workflow Manager.app`. It is staged, ad-hoc
signed, and verified outside the Dropbox-backed repository before archiving;
this avoids CloudStorage metadata invalidating the bundle signature. The
release build contains its Python and Tkinter runtime. End-user Macs need the
macOS `ssh` and `scp` commands but do not need Python installed.
Build separately for each supported processor architecture unless the release
process is deliberately configured and tested to produce a universal binary.

For a quick developer-only structure test, use:

```bash
python3 deployment/macos/build_app.py --development
```

That development bundle uses the Mac's `python3` and is not the distributable
artifact.

The app stores only non-secret SSH settings in the user's Application Support
folder. Authentication remains with the user's normal SSH agent or keychain.
Verified stills go into the user's Caches folder and are disposable.

## Isolated Firebird test launcher

After `deployment/testing/setup_firebird_test.sh` has completed, launch the
development GUI with its Firebird test fields prefilled:

```bash
deployment/testing/open_mac_test_app.sh
```

It uses the existing `firebird` SSH alias and the `vformic1-swat` account. The
temporary profile contains no password or private key; SSH continues to use
the user's configured keychain/agent settings.

## Signing and notarization

PyInstaller gives the local bundle an ad-hoc signature. It is **not signed with
a trusted Apple Developer ID and is not notarized**. A lab-wide release requires
an Apple Developer ID Application certificate and notarization credentials.
After building on a controlled release Mac:

```bash
release_dir="$(mktemp -d)"
ditto -x -k \
  "dist/IDtracker Workflow Manager.zip" \
  "$release_dir"

codesign --deep --force --options runtime \
  --sign "Developer ID Application: ORGANIZATION (TEAMID)" \
  "$release_dir/IDtracker Workflow Manager.app"

ditto -c -k --keepParent \
  "$release_dir/IDtracker Workflow Manager.app" \
  "$release_dir/IDtracker Workflow Manager.zip"

xcrun notarytool submit \
  "$release_dir/IDtracker Workflow Manager.zip" \
  --keychain-profile "NOTARY_PROFILE" --wait

xcrun stapler staple "$release_dir/IDtracker Workflow Manager.app"
```

Do not distribute a build as signed or notarized unless those commands
succeed and `codesign --verify --deep --strict` plus `spctl --assess` pass.
Re-archive the stapled app as the final distributable.
