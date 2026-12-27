# -*- coding: utf-8 -*-
"""실전투자 하루 실행 — 판단 → 집행 → 보고 (평일 09:12, 모의 계좌·아침 브리핑과 무관).

  python scripts/broker_sync.py --dry    주문·기록 없이 판단만 출력
  python scripts/broker_sync.py          판단하고, 스위치가 모두 켜져 있으면 주문
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="주문·기록 없이 판단만")
    args = ap.parse_args()

    from agents import broker_sync, real_fund
    if not args.dry and not broker_sync.market_open():
        print("장 시간 외 — 스킵")
        return
    msg = real_fund.run(dry=args.dry)
    if not msg:
        print("실전투자 설정 없음 — 스킵")
        return
    if args.dry:
        print(msg)
        return
    from agents.notify import send_telegram
    # 보고문(운용자산·보유 내역)은 텔레그램으로만 보낸다. 공개 저장소의 실행 로그는 누구나 볼 수 있다
    print(f"sent={send_telegram(msg)}")


if __name__ == "__main__":
    main()
