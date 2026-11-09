"""Windows notifications when an export finishes or fails.

A toast is shown through Windows PowerShell's WinRT bridge, so nothing extra is
installed. It is fire-and-forget: a failure here never affects the export.
``CUTROOM_NOTIFY=off`` turns it off (tests do).
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

log = logging.getLogger("cutroom.notify")

# Windows PowerShell's registered app ID, so the toast shows without registering our own.
APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"

SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($env:CUTROOM_TOAST_XML)
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:CUTROOM_TOAST_APP).Show($toast)
"""


def enabled() -> bool:
    return os.name == "nt" and os.environ.get("CUTROOM_NOTIFY", "on").lower() != "off"


def toast_xml(title: str, body: str, open_path: str | None = None) -> str:
    """The toast's XML. Clicking it opens ``open_path`` when given."""
    launch = ""
    if open_path:
        launch = f" activationType=\"protocol\" launch={quoteattr(Path(open_path).resolve().as_uri())}"
    return (
        f"<toast{launch}><visual><binding template=\"ToastGeneric\">"
        f"<text>{escape(title)}</text><text>{escape(body)}</text>"
        f"</binding></visual></toast>"
    )


def toast(title: str, body: str, open_path: str | None = None) -> None:
    if not enabled():
        return
    env = {**os.environ, "CUTROOM_TOAST_XML": toast_xml(title, body, open_path), "CUTROOM_TOAST_APP": APP_ID}
    try:
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", SCRIPT],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )  # fmt: skip
    except OSError as exc:
        log.info("Couldn't show a notification: %s", exc)
