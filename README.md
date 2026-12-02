# Photo Organizer

A free, local photo and video organizer for personal, noncommercial use. Designed for sorting exported phone albums, computer folders, external drives, and multiple backups. All features are available without an account, payment, or photo uploads.

## What problems does it solve?

- **Too many photos to sort manually:** Quickly decide what to keep or discard using the arrow keys or on-screen controls. Undo decisions and resume unfinished sorting sessions.
- **Duplicate photos and videos taking up storage:** Find identical files and review groups of visually similar photos or videos, including burst shots, resized images, and compressed copies.
- **Overlapping backups across devices:** Compare a folder against multiple reference folders to identify content that has already been backed up, without modifying the reference folders.
- **Live Photos and RAW+JPG pairs getting separated:** Recognize related files and handle them together.
- **Accidental deletion and privacy concerns:** Process everything locally. Rejected files are moved to a separate folder for review rather than permanently deleted by the application.

> Initial public preview based on the v5.7 client. Test with copies of sample files before organizing your only copy of important photos. Installation on physical Windows and macOS devices has not yet been fully validated.

## Features

| Feature | Description |
| --- | --- |
| Quick photo and video sorting | Left arrow to discard, right arrow to keep, Z to undo. On-screen controls are also available. Supports Live Photo and RAW+JPG groups. |
| Exact duplicate detection | Compare file contents regardless of filename or subfolder location. |
| Similar photo detection | Group potentially similar burst shots, resized images, and compressed copies. Compare images at larger sizes and review their resolutions before confirming. |
| Similar video detection | Find potentially matching videos across resolutions and compression formats. Detection is not guaranteed; trimmed videos and videos with added intros or outros are not currently supported. |
| Cross-folder comparison | Search within a single folder or compare against multiple read-only reference folders. |
| Safe file handling | Move rejected files to the `不要` (Discarded) folder inside the original directory, preserving subfolder structure. Undo is available during the current session. No permanent deletion within the app. |
| Local processing | No account, paid feature unlocks, or photo uploads. Sorting progress and duplicate detection caches are stored locally. |

## License

This project is **source-available and free for noncommercial use**. It is not distributed under an open-source license that permits commercial use.

Personal noncommercial use, study, research, testing, and noncommercial copying, modification, and redistribution are permitted subject to the license terms.

Selling the software or modified versions, using it in paid services, integrating it into commercial products, using it for for-profit business operations, or otherwise deriving direct or indirect commercial gain requires prior written permission from the copyright holder.

See the [Noncommercial Use License](LICENSE) for full terms. Third-party dependencies remain subject to their respective licenses.

## Getting started

Download and extract the source code. Python 3.9 or later is required; Python 3.11 or 3.12 is recommended. An internet connection is required for the initial installation of dependencies, but not for running the application or processing photos.

- **Windows:** Double-click `启动-Windows.bat`.
- **macOS:** Run `bash start_unix.sh` in the project directory, or double-click `启动-macOS.command` (you may need to grant execution permission).
- **Linux:** Run `bash 启动-Linux.sh`.

Alternatively, start the application manually, preferably in a virtual environment:

```sh
python -m pip install -r requirements.txt
python app.py
```

The application listens only on `127.0.0.1` and opens in your default browser. Do not expose the local service to the internet or your local network.

## Important notes

- Similar photo and video matches are suggestions, not proof of identical content. Review each group before confirming. Some HEVC videos may require the system media player.
- HEIC, RAW, and video support depend on optional dependencies and system capabilities. The application indicates when preview support is limited.
- Sorting progress and duplicate detection caches are stored in the selected local directory. Undo history is available only during the current session. After closing the application, moved files can still be recovered manually from the `不要` folder.
- Verify the files you intend to keep and make a backup before manually clearing the discarded files folder.

## Testing

Tests use temporary, generated photos and videos rather than real private media:

```sh
python -m pip install pytest
python -m pytest -q
```

This project does not include the former paid version's backend, payment processing, activation services, or account information.
