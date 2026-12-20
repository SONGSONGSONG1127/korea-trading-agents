# -*- coding: utf-8 -*-
"""텔레그램 리모컨 명령 처리 (PC 작업 스케줄러 KTA-remote 가 몇 분마다 실행)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if __name__ == "__main__":
    from agents import remote
    try:
        print(f"processed={remote.process()}")
    except Exception as e:
        print(f"error={type(e).__name__}")
