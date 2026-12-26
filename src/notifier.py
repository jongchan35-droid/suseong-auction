from __future__ import annotations

import argparse
import html
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

logger = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
TELEGRAM_API_BASE = "https://api.telegram.org"


def format_krw_short(amount: Any) -> str:
    """원 단위 금액을 한국어 억/만원 표기로 변환한다."""
    if not isinstance(amount, (int, float)):
        return "N/A"
    sign = "-" if amount < 0 else ""
    abs_val = abs(int(round(amount)))
    eok = abs_val // 100_000_000
    man = round((abs_val % 100_000_000) / 10_000)
    if eok > 0 and man > 0:
        return f"{sign}{eok}억 {man:,}만원"
    if eok > 0:
        return f"{sign}{eok}억원"
    return f"{sign}{man:,}만원"


def _extract_report_date(generated_at: Optional[str]) -> str:
    if generated_at and len(str(generated_at)) >= 10:
        return str(generated_at)[:10]
    return datetime.now(KST).strftime("%Y-%m-%d")


def format_weekly_telegram_message(
    report: Dict[str, Any],
    dashboard_url: str = "",
) -> str:
    """주간 보고서 dict를 텔레그램 HTML 메시지로 포맷한다."""
    report_date = _extract_report_date(report.get("generated_at"))
    summary = report.get("summary") or {}
    grades = summary.get("grade_distribution") or {}

    total_count = int(summary.get("total_count", 0))
    evaluated_count = int(summary.get("evaluated_count", 0))
    excluded_count = int(summary.get("excluded_count", 0))
    s_count = int(grades.get("S", 0))
    a_count = int(grades.get("A", 0))

    lines: List[str] = [
        f"<b>[수성구 경매 주간 보고] {html.escape(report_date)}</b>",
        "",
        f"• 총 진행 건수: <b>{total_count}건</b> (평가 {evaluated_count}건 · 제외 {excluded_count}건)",
        f"• 추천 등급 현황: <b>S등급 {s_count}건</b> / <b>A등급 {a_count}건</b>",
        "",
    ]

    all_items = report.get("all_items") or []
    sa_items = [item for item in all_items if item.get("grade") in ("S", "A")]

    if not sa_items:
        lines.append("<b>금주 S/A등급 추천 물건 없음</b>")
    else:
        lines.append("<b>[S·A등급 핵심 후보]</b>")
        for item in sa_items:
            grade = html.escape(str(item.get("grade", "")))
            total_score = int(item.get("total_score") or 0)
            dong = html.escape(str(item.get("dong", "")))
            complex_name = html.escape(str(item.get("complex_name", "")))
            area = float(item.get("exclusive_area_m2") or 0.0)
            min_bid = format_krw_short(item.get("min_bid_price"))
            dr = item.get("discount_rate")
            dr_str = f"{float(dr):.1f}%" if isinstance(dr, (int, float)) else "시세N/A"
            sale_date = html.escape(str(item.get("sale_date") or "-"))

            line = (
                f"• <b>[{grade}/{total_score}점]</b> {dong} {complex_name} ({area:.1f}㎡)"
                f" | {min_bid}({dr_str}) | {sale_date}"
            )
            warnings = item.get("warnings") or []
            if warnings:
                warn_text = html.escape(", ".join(str(w) for w in warnings))
                line += f" <i>⚠ {warn_text}</i>"
            lines.append(line)

    clean_url = (dashboard_url or "").strip()
    if clean_url:
        escaped_url = html.escape(clean_url, quote=True)
        lines.append("")
        lines.append(f'🔗 <a href="{escaped_url}">대시보드 바로가기</a>')

    return "\n".join(lines)


def send_telegram_message(
    text: str,
    bot_token: Optional[str] = None,
    chat_id: Optional[str] = None,
    env_path: Optional[str | Path] = None,
    timeout: int = 15,
) -> Dict[str, Any]:
    """텔레그램 Bot API(sendMessage)로 HTML 메시지를 발송한다."""
    if env_path is not None:
        load_dotenv(dotenv_path=env_path)
    else:
        load_dotenv()

    token = (bot_token if bot_token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
    target_chat_id = (chat_id if chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "")).strip()

    if not token or not target_chat_id:
        raise ValueError(
            "TELEGRAM_BOT_TOKEN 또는 TELEGRAM_CHAT_ID 환경변수가 설정되지 않았습니다."
        )

    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"
    payload = {
        "chat_id": target_chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }

    try:
        response = requests.post(url, json=payload, timeout=timeout)
        response.raise_for_status()
        body = response.json()
    except requests.RequestException as exc:
        # 토큰이 포함된 URL이 예외 체인에 노출되지 않도록 from None 처리
        raise RuntimeError(
            f"텔레그램 API 호출 실패 (error={type(exc).__name__})"
        ) from None
    except ValueError:
        raise RuntimeError("텔레그램 API 응답 JSON 파싱 실패") from None

    if not body.get("ok"):
        desc = body.get("description", "unknown error")
        raise RuntimeError(f"텔레그램 메시지 발송 거부 ({desc})")

    return body


def notify_weekly_report(
    report: Dict[str, Any],
    env_path: Optional[str | Path] = None,
    dry_run: bool = False,
) -> Optional[Dict[str, Any]]:
    """주간 보고서 텔레그램 알림을 생성·발송한다. 환경변수 미설정 시 경고 후 건너뛴다."""
    if env_path is not None:
        load_dotenv(dotenv_path=env_path)
    else:
        load_dotenv()

    dashboard_url = os.getenv("DASHBOARD_URL", "").strip()
    message = format_weekly_telegram_message(report, dashboard_url=dashboard_url)

    if dry_run:
        logger.info("텔레그램 알림 dry-run 모드 (발송 생략)")
        print(message)
        return {"ok": True, "dry_run": True, "message": message}

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        logger.warning(
            "TELEGRAM_BOT_TOKEN 또는 TELEGRAM_CHAT_ID가 설정되지 않아 텔레그램 알림을 건너뜁니다."
        )
        return None

    result = send_telegram_message(
        text=message,
        bot_token=token,
        chat_id=chat_id,
        env_path=env_path,
    )
    logger.info("텔레그램 주간 보고 알림 발송 완료")
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="수성구 경매 주간 보고 텔레그램 단건 발송 도구")
    parser.add_argument(
        "--report",
        default=str(PROJECT_ROOT / "data" / "weekly_report.json"),
        help="발송할 주간 리포트 JSON 경로 (기본값: data/weekly_report.json)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="실제 발송 대신 텔레그램 메시지 본문만 콘솔에 출력",
    )
    return parser.parse_args()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    args = parse_args()
    report_path = Path(args.report)
    if not report_path.exists():
        raise FileNotFoundError(f"리포트 파일을 찾을 수 없습니다: {report_path}")

    report = json.loads(report_path.read_text(encoding="utf-8"))
    notify_weekly_report(report, env_path=PROJECT_ROOT / ".env", dry_run=args.dry_run)


if __name__ == "__main__":
    main()
