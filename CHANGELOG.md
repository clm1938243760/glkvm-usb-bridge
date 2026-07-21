# Version History

## v0.86 - 2026-07-21

Repository normalization and first formal GitHub Release.

### Changed

- Aligned Git Tag, `VERSION`, `pyproject.toml`, and changelog version metadata.
- Added a reproducible deployment archive for release installation.
- No runtime behavior changed from `v0.85`.

## v0.85 - 2026-07-02

GLKVM gateway build with multi-profile selection, esophageal motility entry, and a larger field-facing display UI.

### Added

- Esophageal motility profile and fixed-coordinate HID workflow.
- Hardware button project selection using `KEY_UP` to switch and `KEY_DOWN` to confirm.
- Profile-specific wait prompts after save/transfer steps.
- Dedicated project-selection display layout with highlighted rows.

### Changed

- The GLKVM panel now uses a near-fullscreen status layout.
- Removed the top "医疗智能网关" header and bottom `GLKVM Gateway` label.
- Moved the device IP to the lower-right corner in small footer text.
- Enlarged project-choice rows and option text to reduce overlap on the small screen.

### Verified

- Local unit tests: 55 passing.
- Deployed runtime path: `/userdata/rk_gateway`.
- Device health check passed on GLKVM `192.168.20.109`.
- Active profile: `esophageal_motility`.
- Scanner, hardware buttons, HID, display, MSC, and report-upload workers reported healthy.

## v0.8 - 2026-06-30

Stable GLKVM gateway build for the BodyPass workflow.

### Added

- BodyPass profile architecture with `profiles.active` and per-profile templates.
- Barcode workflow: scan patient code, query patient API, match exam item, and execute one-click HID entry.
- Multiple exam-item selection by scanner input (`1`, `2`, `3`) with status shown on the GLKVM panel.
- GLKVM panel status UI for startup, waiting, querying, processing, selection, completion, USB processing, and errors.
- USB report workflow using the writable mass-storage image:
  - watch `ums_shared.img`
  - wait for quiet time
  - detach the USB disk from Windows
  - read PDF files from the FAT image
  - reattach the USB disk quickly
  - upload copied PDF reports from the local report directory
- GLKVM websocket mouse backend for absolute clicks through the vendor KVM API.
- Scanner auto-detection from `/dev/input/event*`.
- Manual APIs for health, status, scanner discovery, template validation, scan preview, HID typing/clicking, MSC scan, and report scan.

### Changed

- HID CapsLock handling now uses `/dev/hidg0` LED output reports instead of PowerShell.
- Before automatic entry, and again before the `patient_id` field, the gateway confirms CapsLock state.
- When the current LED state is unavailable, the gateway toggles ScrollLock twice to force Windows to send a fresh LED report.
- ASCII typing now uses the confirmed CapsLock state:
  - uppercase letters are sent without Shift when CapsLock is on
  - lowercase letters are sent with Shift when CapsLock is on
- Chinese/non-ASCII input still uses PowerShell only for `Set-Clipboard`, not for CapsLock detection.
- Report upload no longer keeps the Windows USB disk detached while waiting for the upload API when `upload_before_reattach` is false.

### Verified

- Local unit tests: 41 passing.
- Deployed runtime path: `/userdata/rk_gateway`.
- Device health check passed on GLKVM `192.168.20.109`.
- Active profile: `bodypass`.
- Scanner, HID, display, MSC, and report-upload workers reported healthy.
