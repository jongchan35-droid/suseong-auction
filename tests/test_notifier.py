from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.main import run_pipeline
from src.notifier import (
    format_krw_short,
    format_weekly_telegram_message,
    notify_weekly_report,
    send_telegram_message,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_format_krw_short():
    assert format_krw_short(510000000) == "5억 1,000만원"
    assert format_krw_short(300000000) == "3억원"
    assert format_krw_short(95000000) == "9,500만원"
    assert format_krw_short("N/A") == "N/A"


def test_format_message_with_sa_candidates():
    report = {
        "generated_at": "2026-12-26T22:30:00+09:00",
        "summary": {
            "total_count": 10,
            "evaluated_count": 7,
            "excluded_count": 3,
            "grade_distribution": {"S": 1, "A": 1, "B": 2, "C": 3},
        },
        "all_items": [
            {
                "grade": "S",
                "total_score": 92,
                "dong": "신매동",
                "complex_name": "시지효성백년가약1단지",
                "exclusive_area_m2": 129.57,
                "min_bid_price": 510000000,
                "discount_rate": 32.89,
                "sale_date": "2027-01-12",
                "warnings": [],
            },
            {
                "grade": "A",
                "total_score": 70,
                "dong": "수성동1가",
                "complex_name": "수성롯데캐슬더퍼스트",
                "exclusive_area_m2": 84.97,
                "min_bid_price": 640000000,
                "discount_rate": 19.65,
                "sale_date": "2027-01-22",
                "warnings": ["선순위임차인"],
            },
            {
                "grade": "B",
                "total_score": 59,
                "dong": "만촌동",
                "complex_name": "만촌삼정그린코아에듀파크",
                "exclusive_area_m2": 84.98,
                "min_bid_price": 1098000000,
                "discount_rate": 6.71,
                "sale_date": "2027-01-25",
                "warnings": [],
            },
        ],
    }

    msg = format_weekly_telegram_message(
        report, dashboard_url="https://example.github.io/suseong-auction/"
    )
    assert "[수성구 경매 주간 보고] 2026-12-26" in msg
    assert "총 진행 건수: <b>10건</b>" in msg
    assert "S등급 1건" in msg and "A등급 1건" in msg
    assert "[S/92점]" in msg
    assert "신매동 시지효성백년가약1단지 (129.6㎡) | 5억 1,000만원(32.9%) | 2027-01-12" in msg
    assert "[A/70점]" in msg
    assert "선순위임차인" in msg
    assert "만촌삼정그린코아에듀파크" not in msg  # B등급은 S·A 후보 리스트 미포함
    assert 'href="https://example.github.io/suseong-auction/"' in msg


def test_format_message_when_zero_sa_candidates():
    report = {
        "generated_at": "2026-12-26T22:30:00+09:00",
        "summary": {
            "total_count": 3,
            "evaluated_count": 2,
            "excluded_count": 1,
            "grade_distribution": {"S": 0, "A": 0, "B": 1, "C": 1},
        },
        "all_items": [
            {
                "grade": "B",
                "total_score": 60,
                "dong": "만촌동",
                "complex_name": "테스트단지",
                "exclusive_area_m2": 84.0,
                "min_bid_price": 700000000,
                "discount_rate": 10.0,
                "sale_date": "2027-01-25",
            }
        ],
    }

    msg = format_weekly_telegram_message(report, dashboard_url="")
    assert "[수성구 경매 주간 보고] 2026-12-26" in msg
    assert "금주 S/A등급 추천 물건 없음" in msg
    assert "대시보드 바로가기" not in msg


def test_send_telegram_message_masks_token_on_network_error():
    secret_token = "999999:SUPER_SECRET_BOT_TOKEN"
    with patch("src.notifier.requests.post", side_effect=requests.ConnectionError(f"https://api.telegram.org/bot{secret_token}/sendMessage")):
        with pytest.raises(RuntimeError) as exc_info:
            send_telegram_message("hello", bot_token=secret_token, chat_id="12345")
    assert secret_token not in str(exc_info.value)


def test_send_telegram_message_success():
    mock_resp = MagicMock()
    mock_resp.json.return_value = {"ok": True, "result": {"message_id": 42}}
    mock_resp.raise_for_status.return_value = None

    with patch("src.notifier.requests.post", return_value=mock_resp) as mock_post:
        res = send_telegram_message("test message", bot_token="123:ABC", chat_id="98765")

    assert res["ok"] is True
    mock_post.assert_called_once()
    args, kwargs = mock_post.call_args
    assert args[0] == "https://api.telegram.org/bot123:ABC/sendMessage"
    assert kwargs["json"]["chat_id"] == "98765"
    assert kwargs["json"]["parse_mode"] == "HTML"


def test_notify_skips_gracefully_when_env_missing(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    res = notify_weekly_report({"summary": {}, "all_items": []}, env_path=Path("/nonexistent/.env"))
    assert res is None


def test_pipeline_no_notify_and_docs_mirroring(tmp_path):
    out_main = tmp_path / "data" / "weekly_report.json"
    out_docs = tmp_path / "docs" / "data" / "weekly_report.json"

    with patch("src.main.notify_weekly_report") as mock_notify:
        run_pipeline(
            source="csv",
            csv_path=PROJECT_ROOT / "data" / "weekly_auctions_sample.csv",
            output_path=out_main,
            docs_output_path=out_docs,
            offline=True,
            cache_dir=PROJECT_ROOT / "data" / "cache_live",
            no_notify=True,
            reference_date=date(2026, 12, 26),
            project_root=PROJECT_ROOT,
        )

    assert out_main.exists()
    assert out_docs.exists()
    mock_notify.assert_not_called()
