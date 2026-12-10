"""
데스크톱 실행기 — 앱을 이 PC에서 띄우고 주소창 없는 전용 창으로 연다.

  pythonw desktop.py        (바탕화면 바로가기가 이 명령을 실행)

창을 닫으면 서버도 같이 종료된다. 이미 실행 중이면 창만 하나 더 연다.
바로가기 만들기:  python desktop.py --install
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT = 8765
URL = f"http://localhost:{PORT}"
NAME = "K-TradingAgents"
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _port_open() -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def _browser() -> str | None:
    cands = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    return next((c for c in cands if os.path.exists(c)), None)


def _python() -> str:
    """콘솔 창이 뜨지 않도록 서버는 python.exe + CREATE_NO_WINDOW 로 실행."""
    exe = Path(sys.executable)
    py = exe.with_name("python.exe")
    return str(py if py.exists() else exe)


def run() -> None:
    server = None
    if not _port_open():
        server = subprocess.Popen(
            [_python(), "-m", "streamlit", "run", str(ROOT / "app.py"),
             "--server.headless", "true", "--server.port", str(PORT),
             "--server.address", "127.0.0.1", "--browser.gatherUsageStats", "false"],
            cwd=str(ROOT), creationflags=_NO_WINDOW,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(240):            # 최대 60초 대기
            if _port_open() or server.poll() is not None:
                break
            time.sleep(0.25)

    br = _browser()
    try:
        if br:
            # 전용 프로필 → 이 창이 닫힐 때까지 프로세스가 유지된다
            prof = Path(tempfile.gettempdir()) / "ktrading_app_profile"
            subprocess.run([br, f"--app={URL}", f"--user-data-dir={prof}",
                            "--window-size=1500,950", "--no-first-run"])
        else:
            import webbrowser
            webbrowser.open(URL)
            if server:
                server.wait()
    finally:
        if server and server.poll() is None:
            subprocess.run(["taskkill", "/PID", str(server.pid), "/T", "/F"],
                           creationflags=_NO_WINDOW,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _make_icon() -> Path | None:
    ico = ROOT / "assets" / "app.ico"
    if ico.exists():
        return ico
    try:
        from PIL import Image, ImageDraw
        ico.parent.mkdir(exist_ok=True)
        s = 256
        im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([8, 8, s - 8, s - 8], radius=48, fill=(17, 24, 39, 255))
        bars = [(48, 150, 200), (98, 110, 200), (148, 130, 200), (198, 60, 200)]
        cols = [(239, 68, 68), (239, 68, 68), (59, 130, 246), (239, 68, 68)]
        for (x, top, bot), c in zip(bars, cols):
            d.rounded_rectangle([x - 16, top, x + 16, bot], radius=6, fill=c + (255,))
        d.line([(40, 120), (98, 84), (148, 104), (214, 40)], fill=(250, 204, 21, 255), width=10)
        im.save(ico, sizes=[(256, 256), (64, 64), (48, 48), (32, 32), (16, 16)])
        return ico
    except Exception:
        return None


def install() -> None:
    """바탕화면에 바로가기 생성 (Windows)."""
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    target = pyw if pyw.exists() else exe
    ico = _make_icon()
    ps = (
        "$d=[Environment]::GetFolderPath('Desktop');"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d '" + NAME + ".lnk'));"
        f"$s.TargetPath='{target}';"
        f"$s.Arguments='\"{ROOT / 'desktop.py'}\"';"
        f"$s.WorkingDirectory='{ROOT}';"
        + (f"$s.IconLocation='{ico}';" if ico else "")
        + "$s.Description='K-TradingAgents';$s.Save();Write-Output (Join-Path $d '" + NAME + ".lnk')"
    )
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                         capture_output=True, text=True)
    print(out.stdout.strip() or out.stderr.strip())


if __name__ == "__main__":
    install() if "--install" in sys.argv else run()
