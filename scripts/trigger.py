# -*- coding: utf-8 -*-
"""
GitHub Actions 수동 실행 버튼을 대신 누르는 스크립트 (Windows 작업 스케줄러용).

배경: GitHub 무료 예약 실행(cron)이 5~19시간씩 밀리거나 하루 1~2회만 돌아
아침 브리핑·장중 알림이 제때 오지 않았다 (2026-12). 이 PC가 정해진 시각에
workflow_dispatch 를 호출해 즉시 실행시킨다. 실행 자체는 지금처럼 GitHub에서 한다.

  python scripts/trigger.py daily-alert       # 아침 브리핑
  python scripts/trigger.py intraday-watch    # 장중 감시 (장외 시간이면 호출 생략)
  python scripts/trigger.py broker-sync       # 증권사 주문 실행기 (평일 09:12, 장부 → 실제 계좌)
  python scripts/trigger.py --install         # 작업 스케줄러 등록
  python scripts/trigger.py --uninstall       # 등록 해제

토큰은 이 PC의 git 원격 주소에 저장된 것을 그대로 쓴다 (코드·로그에 남기지 않는다).
"""
from __future__ import annotations

import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / ".cache" / "trigger.log"
WORKFLOWS = {"daily-alert": "daily-alert.yml", "intraday-watch": "intraday-watch.yml",
             "broker-sync": "broker-sync.yml"}
TASKS = ("KTA-briefing", "KTA-intraday", "KTA-broker", "KTA-remote")
_NOWIN = 0x08000000 if sys.platform == "win32" else 0


def _log(msg: str) -> None:
    try:
        LOG.parent.mkdir(exist_ok=True)
        old = LOG.read_text(encoding="utf-8").splitlines()[-400:] if LOG.exists() else []
        old.append(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}")
        LOG.write_text("\n".join(old) + "\n", encoding="utf-8")
    except Exception:
        pass


def _remote() -> tuple[str, str, str]:
    url = subprocess.run(["git", "-C", str(ROOT), "remote", "get-url", "origin"],
                         capture_output=True, text=True, creationflags=_NOWIN).stdout.strip()
    m = re.match(r"https://(?:[^:@/]+:)?([^@/]+)@github\.com/([^/]+)/([^/.]+)", url)
    if not m:
        raise RuntimeError("git 원격 주소에서 토큰을 찾지 못함")
    return m.group(1), m.group(2), m.group(3)


def _market_hours() -> bool:
    """KR 09:00~15:40 KST 또는 US 장중(넉넉히 22:30~06:10 KST), 평일 기준. 판단 실패 시 True."""
    try:
        now = datetime.now(timezone(timedelta(hours=9)))
        t = now.hour * 60 + now.minute
        wd = now.weekday()
        kr = wd < 5 and 9 * 60 <= t <= 15 * 60 + 40
        us = (wd < 5 and t >= 22 * 60 + 30) or (1 <= wd <= 5 and t <= 6 * 60 + 10)
        return kr or us
    except Exception:
        return True


def dispatch(name: str) -> bool:
    import requests
    if name == "intraday-watch" and not _market_hours():
        return True
    try:
        tok, owner, repo = _remote()
        r = requests.post(
            f"https://api.github.com/repos/{owner}/{repo}/actions/workflows/{WORKFLOWS[name]}/dispatches",
            headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
            json={"ref": "main"}, timeout=30)
        ok = r.status_code == 204
        _log(f"{name} → {'실행 요청됨' if ok else f'실패 HTTP {r.status_code}'}")
        return ok
    except Exception as e:
        _log(f"{name} → 오류 {type(e).__name__}: {str(e)[:120]}")
        return False


def _ps(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-Command", script],
                          capture_output=True, text=True, creationflags=_NOWIN)


def install() -> None:
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pyw if pyw.exists() else sys.executable)
    me = str(Path(__file__).resolve())
    remote = str(Path(__file__).resolve().with_name("remote.py"))
    script = f"""
$ErrorActionPreference = 'Stop'
$set = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
$a1 = New-ScheduledTaskAction -Execute '{exe}' -Argument '"{me}" daily-alert' -WorkingDirectory '{ROOT}'
$t1 = New-ScheduledTaskTrigger -Daily -At 07:00
Register-ScheduledTask -TaskName 'KTA-briefing' -Action $a1 -Trigger $t1 -Settings $set -Description 'K-TradingAgents 아침 브리핑 실행 요청' -Force | Out-Null
$days = 'Monday','Tuesday','Wednesday','Thursday','Friday'
$a2 = New-ScheduledTaskAction -Execute '{exe}' -Argument '"{me}" intraday-watch' -WorkingDirectory '{ROOT}'
$kr = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At 09:05
$kr.Repetition = (New-ScheduledTaskTrigger -Once -At 09:05 -RepetitionInterval (New-TimeSpan -Minutes 30) -RepetitionDuration (New-TimeSpan -Hours 6 -Minutes 40)).Repetition
$us = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At 23:35
$us.Repetition = (New-ScheduledTaskTrigger -Once -At 23:35 -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Hours 6 -Minutes 40)).Repetition
$set2 = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName 'KTA-intraday' -Action $a2 -Trigger $kr,$us -Settings $set2 -Description 'K-TradingAgents 장중 감시 실행 요청' -Force | Out-Null
$a3 = New-ScheduledTaskAction -Execute '{exe}' -Argument '"{me}" broker-sync' -WorkingDirectory '{ROOT}'
$t3 = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At 09:12
Register-ScheduledTask -TaskName 'KTA-broker' -Action $a3 -Trigger $t3 -Settings $set -Description 'K-TradingAgents 증권사 주문 실행 요청' -Force | Out-Null
$a4 = New-ScheduledTaskAction -Execute '{exe}' -Argument '"{remote}"' -WorkingDirectory '{ROOT}'
$t4 = New-ScheduledTaskTrigger -Once -At 00:00 -RepetitionInterval (New-TimeSpan -Minutes 3)
Register-ScheduledTask -TaskName 'KTA-remote' -Action $a4 -Trigger $t4 -Settings $set2 -Description 'K-TradingAgents 텔레그램 리모컨 명령 처리' -Force | Out-Null
'ok'
"""
    r = _ps(script)
    print(r.stdout.strip() or r.stderr.strip())


def uninstall() -> None:
    for t in TASKS:
        _ps(f"Unregister-ScheduledTask -TaskName '{t}' -Confirm:$false")
    print("removed")


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "--install":
        install()
    elif arg == "--uninstall":
        uninstall()
    elif arg in WORKFLOWS:
        sys.exit(0 if dispatch(arg) else 1)
    else:
        print(__doc__)
