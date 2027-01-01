"""The two saved keys (Gmail app password, Tavily), read from the computer's own password store:
the Keychain on a Mac, Credential Manager on Windows. Never printed, logged or written to a file.

Save one (it asks for the value and does not show it):  python -m jobsearch.keys gmail | tavily
"""
from __future__ import annotations

import subprocess
import sys

GMAIL, TAVILY = "jobsearch-gmail", "jobsearch-tavily"
WINDOWS = sys.platform == "win32"


def read(service: str, account: str, run=subprocess.run) -> str | None:
    """The saved value, or None. `run` is replaced in tests, which then check the Mac command on any computer."""
    if WINDOWS and run is subprocess.run:
        return _win_read(f"{service}:{account}")
    try:
        r = run(["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                capture_output=True, text=True)
    except OSError:
        return None
    return r.stdout.rstrip("\r\n") if r.returncode == 0 and (r.stdout or "").strip() else None


# ---------- Windows Credential Manager (advapi32, no extra package) ----------

def _win():
    import ctypes
    from ctypes import wintypes as w

    class Credential(ctypes.Structure):
        _fields_ = [("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR), ("Comment", w.LPWSTR),
                    ("LastWritten", w.FILETIME), ("BlobSize", w.DWORD), ("Blob", ctypes.POINTER(ctypes.c_ubyte)),
                    ("Persist", w.DWORD), ("AttributeCount", w.DWORD), ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR)]

    api = ctypes.WinDLL("advapi32", use_last_error=True)
    api.CredReadW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.POINTER(Credential))]
    api.CredWriteW.argtypes = [ctypes.POINTER(Credential), w.DWORD]
    api.CredFree.argtypes = [ctypes.c_void_p]
    return ctypes, api, Credential


def _win_read(target: str) -> str | None:
    ctypes, api, Credential = _win()
    p = ctypes.POINTER(Credential)()
    if not api.CredReadW(target, 1, 0, ctypes.byref(p)):        # 1 = a generic credential
        return None
    try:
        return ctypes.string_at(p.contents.Blob, p.contents.BlobSize).decode("utf-16-le") or None
    finally:
        api.CredFree(p)


def _win_write(target: str, user: str, value: str) -> None:
    ctypes, api, Credential = _win()
    raw = value.encode("utf-16-le")
    blob = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    c = Credential(Type=1, TargetName=target, BlobSize=len(raw), Persist=2, UserName=user,     # 2 = kept on this computer
                   Blob=ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte)))
    if not api.CredWriteW(ctypes.byref(c), 0):
        raise OSError(f"Windows did not save the key (error {ctypes.get_last_error()})")


def main(which: str) -> int:
    import getpass
    from .agents import scout_profile
    if which == "gmail":
        account = (scout_profile.load_profile() or {}).get("gmail_address") or ""
        service, ask = GMAIL, f"Gmail app password for {account} (16 letters)"
        if not account:
            print("No gmail_address in data/scout.yaml yet.")
            return 1
    else:
        account, service, ask = "tavily", TAVILY, "Tavily key (starts with tvly-)"
    if not WINDOWS:
        print(f"On a Mac: security add-generic-password -s {service} -a {account} -w")
        return 1
    if read(service, account):
        print(f"{which}: already saved.")
        return 0
    value = getpass.getpass(f"{ask}, then Enter (nothing shows while you paste; empty = later): ").strip()
    if not value:
        print(f"{which}: skipped.")
        return 0
    _win_write(f"{service}:{account}", account, value)
    print(f"{which}: saved.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("gmail", "tavily"):
        sys.exit("usage: python -m jobsearch.keys gmail|tavily")
    sys.exit(main(sys.argv[1]))
