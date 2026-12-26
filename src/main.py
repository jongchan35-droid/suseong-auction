from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.auction_loader import load_auctions
from src.matcher import match_all_auctions
from src.molit_api import MolitTradeClient
from src.notifier import notify_weekly_report
from src.scorer import load_json_config, score_all_items

KST = timezone(timedelta(hours=9))


def setup_logging(log_dir: Path, run_date: date) -> Path:
    """일자별 파이프라인 실행 로그 설정을 초기화한다."""
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"pipeline_{run_date.strftime('%Y%m%d')}.log"

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s")

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root_logger.addHandler(stream_handler)

    return log_path


def build_summary(
    evaluated_items: List[Dict[str, Any]],
    excluded_items: List[Dict[str, Any]],
    unregistered_complexes: List[str],
) -> Dict[str, Any]:
    """주간 보고서 요약 통계를 생성한다."""
    grade_counter = Counter(item.get("grade") for item in evaluated_items if item.get("grade"))
    sa_grade_count = int(grade_counter.get("S", 0) + grade_counter.get("A", 0))

    numeric_discounts = [
        float(item["discount_rate"])
        for item in evaluated_items
        if isinstance(item.get("discount_rate"), (int, float))
    ]
    avg_discount_rate = (
        round(sum(numeric_discounts) / len(numeric_discounts), 2)
        if numeric_discounts
        else None
    )

    dong_counter = Counter(
        str(item.get("dong", "미상")) for item in (evaluated_items + excluded_items)
    )

    return {
        "total_count": len(evaluated_items) + len(excluded_items),
        "evaluated_count": len(evaluated_items),
        "excluded_count": len(excluded_items),
        "sa_grade_count": sa_grade_count,
        "grade_distribution": {
            "S": int(grade_counter.get("S", 0)),
            "A": int(grade_counter.get("A", 0)),
            "B": int(grade_counter.get("B", 0)),
            "C": int(grade_counter.get("C", 0)),
        },
        "avg_discount_rate": avg_discount_rate,
        "dong_distribution": dict(sorted(dong_counter.items())),
        "unregistered_complexes": unregistered_complexes,
    }


def _write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def run_pipeline(
    source: str = "crawl",
    csv_path: Optional[str | Path] = None,
    output_path: Optional[str | Path] = None,
    docs_output_path: Optional[str | Path] = None,
    offline: bool = False,
    refresh_cache: bool = False,
    cache_dir: Optional[str | Path] = None,
    no_notify: bool = False,
    headless: bool = True,
    days: Optional[int] = None,
    reference_date: Optional[date] = None,
    project_root: Path = PROJECT_ROOT,
) -> Dict[str, Any]:
    """수성구 경매 데이터 수집 → 실거래가 매칭 → 스코어링 → 리포트 생성 → 텔레그램 알림 파이프라인."""
    ref_date = reference_date or datetime.now(KST).date()
    log_path = setup_logging(project_root / "logs", ref_date)
    logger = logging.getLogger(__name__)
    logger.info(
        "수성구 아파트 경매 주간 보고 파이프라인 시작 (source=%s, offline=%s, no_notify=%s)",
        source,
        offline,
        no_notify,
    )

    config_dir = project_root / "config"
    scoring_config = load_json_config(config_dir / "scoring_config.json")
    complex_master = load_json_config(config_dir / "complex_master.json")
    alias_map = load_json_config(config_dir / "alias_map.json")

    auctions = load_auctions(
        source=source,
        path=csv_path,
        headless=headless,
        output_dir=project_root / "data" / "input",
        log_dir=project_root / "logs",
        days=days,
    )
    logger.info("경매 데이터 로드 완료: %d건", len(auctions))

    lawd_cd = str(scoring_config.get("region", {}).get("lawd_cd", "27260"))
    fallback_months = int(scoring_config.get("matching", {}).get("fallback_months", 6))

    target_cache_dir = Path(cache_dir) if cache_dir else (project_root / "data" / "cache")
    molit_client = MolitTradeClient(
        cache_dir=target_cache_dir,
        lawd_cd=lawd_cd,
        env_path=project_root / ".env",
    )
    trades = molit_client.fetch_recent_trades(
        reference_date=ref_date,
        months=fallback_months,
        offline=offline,
        refresh_cache=refresh_cache,
    )
    logger.info("실거래가 데이터 준비 완료 (최근 %d개월): %d건", fallback_months, len(trades))

    matched_items = match_all_auctions(
        auction_items=auctions,
        trades=trades,
        alias_map=alias_map,
        matching_config=scoring_config.get("matching"),
        reference_date=ref_date,
    )

    evaluated_items, excluded_items, unregistered_complexes = score_all_items(
        items=matched_items,
        config=scoring_config,
        complex_master=complex_master,
        reference_year=ref_date.year,
    )

    summary = build_summary(evaluated_items, excluded_items, unregistered_complexes)
    report: Dict[str, Any] = {
        "generated_at": datetime.now(KST).isoformat(timespec="seconds"),
        "summary": summary,
        "top5_candidates": evaluated_items[:5],
        "all_items": evaluated_items,
        "excluded_items": excluded_items,
    }

    target_output = Path(output_path) if output_path else (project_root / "data" / "weekly_report.json")
    _write_json(target_output, report)

    # GitHub Pages (/docs 서빙) 용 리포트 동시 동기화 (커스텀 output_path 미지정 또는 명시 시)
    target_docs_output: Optional[Path] = None
    if docs_output_path is not None:
        target_docs_output = Path(docs_output_path)
    elif output_path is None:
        target_docs_output = project_root / "docs" / "data" / "weekly_report.json"

    if target_docs_output is not None and target_docs_output.resolve() != target_output.resolve():
        _write_json(target_docs_output, report)
        logger.info("GitHub Pages 대시보드 데이터 동기화 완료: %s", target_docs_output)

    logger.info(
        "주간 리포트 생성 완료: %s (총 %d건 | 평가 %d건 | 제외 %d건 | S/A등급 %d건)",
        target_output,
        summary["total_count"],
        summary["evaluated_count"],
        summary["excluded_count"],
        summary["sa_grade_count"],
    )

    if no_notify:
        logger.info("--no-notify 옵션이 설정되어 텔레그램 알림 발송을 생략합니다.")
    else:
        notify_weekly_report(report, env_path=project_root / ".env")

    logger.info("실행 로그 저장 위치: %s", log_path)
    return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="대구광역시 수성구 아파트 경매 주간 보고 파이프라인")
    parser.add_argument(
        "--source",
        choices=["crawl", "csv", "dummy"],
        default="crawl",
        help="경매 데이터 소스 (기본값: crawl)",
    )
    parser.add_argument("--csv-path", default=None, help="CSV 소스 사용 시 파일 경로")
    parser.add_argument("--output", default=None, help="출력 리포트 JSON 경로")
    parser.add_argument(
        "--docs-output",
        default=None,
        help="GitHub Pages 대시보드용 JSON 출력 경로 (기본값: docs/data/weekly_report.json)",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="네트워크 호출 없이 로컬 캐시(data/cache/molit_YYYYMM.json)만 사용",
    )
    parser.add_argument(
        "--refresh-cache",
        action="store_true",
        help="과거 완료월 캐시가 있어도 API를 재호출하여 캐시 갱신",
    )
    parser.add_argument(
        "--cache-dir",
        default=None,
        help="실거래가 캐시 디렉토리 경로 (기본값: data/cache)",
    )
    parser.add_argument(
        "--no-notify",
        action="store_true",
        help="텔레그램 알림 발송 생략 (로컬 테스트용)",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="크롤링 시 브라우저 창을 표시 (headless=False 디버깅용)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="크롤링 매각기일 종료일 확장 일수 (미지정 시 대법원 기본값 +14일)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    run_pipeline(
        source=args.source,
        csv_path=args.csv_path,
        output_path=args.output,
        docs_output_path=args.docs_output,
        offline=args.offline,
        refresh_cache=args.refresh_cache,
        cache_dir=args.cache_dir,
        no_notify=args.no_notify,
        headless=not args.headed,
        days=args.days,
    )


if __name__ == "__main__":
    main()
