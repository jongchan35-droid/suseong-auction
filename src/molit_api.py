from __future__ import annotations

import json
import logging
import os
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, unquote

import requests
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

MOLIT_ENDPOINT = (
    "https://apis.data.go.kr/1613000/RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev"
)
DEFAULT_LAWD_CD = "27260"  # 대구광역시 수성구


def get_recent_months(reference_date: Optional[date] = None, months: int = 6) -> List[str]:
    """기준일 포함 최근 N개월의 YYYYMM 문자열 목록을 과거→최신 순으로 반환한다."""
    ref = reference_date or date.today()
    year, month = ref.year, ref.month
    result: List[str] = []
    for _ in range(months):
        result.append(f"{year:04d}{month:02d}")
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    result.reverse()
    return result


def build_molit_request_url(
    service_key: str,
    lawd_cd: str,
    deal_ym: str,
    page_no: int = 1,
    num_of_rows: int = 1000,
) -> str:
    """Decoding 키의 이중 인코딩을 방지하여 국토부 API 요청 URL을 생성한다."""
    cleaned_key = service_key.strip()
    # 이미 인코딩된 문자열이 들어오더라도 한 번만 인코딩되도록 선 unquote 처리
    decoded_key = unquote(cleaned_key)
    encoded_key = quote(decoded_key, safe="")
    return (
        f"{MOLIT_ENDPOINT}"
        f"?serviceKey={encoded_key}"
        f"&LAWD_CD={quote(str(lawd_cd).strip(), safe='')}"
        f"&DEAL_YMD={quote(str(deal_ym).strip(), safe='')}"
        f"&pageNo={int(page_no)}"
        f"&numOfRows={int(num_of_rows)}"
    )


def is_valid_trade(trade: Dict[str, Any]) -> bool:
    """해제사유발생일(cdealDay) 존재 건과 직거래(dealingGbn == '직거래')를 제외한다."""
    cdeal_day = str(trade.get("cdeal_day") or trade.get("cdealDay") or "").strip()
    if cdeal_day:
        return False
    dealing_gbn = str(trade.get("dealing_gbn") or trade.get("dealingGbn") or "").strip()
    if dealing_gbn == "직거래":
        return False
    return True


def _get_xml_text(item: ET.Element, *tags: str) -> str:
    for tag in tags:
        elem = item.find(tag)
        if elem is not None and elem.text is not None:
            text = elem.text.strip()
            if text:
                return text
    return ""


def parse_molit_xml(xml_text: str, lawd_cd: str, deal_ym: str) -> Tuple[List[Dict[str, Any]], int]:
    """국토부 실거래가 XML 응답을 파싱하고 유효 거래 목록과 totalCount를 반환한다."""
    root = ET.fromstring(xml_text)

    result_code = _get_xml_text(root, "./header/resultCode", "resultCode")
    result_msg = _get_xml_text(root, "./header/resultMsg", "resultMsg")
    if result_code and result_code not in ("00", "000"):
        raise RuntimeError(f"국토부 API 오류 응답 (code={result_code}, msg={result_msg})")

    total_count_text = _get_xml_text(root, "./body/totalCount", "totalCount")
    total_count = int(total_count_text) if total_count_text.isdigit() else 0

    trades: List[Dict[str, Any]] = []
    for node in root.findall(".//item"):
        cdeal_day = _get_xml_text(node, "cdealDay", "해제사유발생일")
        dealing_gbn = _get_xml_text(node, "dealingGbn", "거래유형")
        if not is_valid_trade({"cdeal_day": cdeal_day, "dealing_gbn": dealing_gbn}):
            continue

        deal_amount_raw = _get_xml_text(node, "dealAmount", "거래금액").replace(",", "")
        if not deal_amount_raw:
            continue
        deal_price = int(deal_amount_raw) * 10000

        area_raw = _get_xml_text(node, "excluUseAr", "전용면적")
        if not area_raw:
            continue
        exclusive_area_m2 = float(area_raw)

        floor_raw = _get_xml_text(node, "floor", "층")
        floor = int(floor_raw) if floor_raw.lstrip("-").isdigit() else 0

        deal_year = _get_xml_text(node, "dealYear", "년") or deal_ym[:4]
        deal_month = (_get_xml_text(node, "dealMonth", "월") or deal_ym[4:]).zfill(2)
        deal_day = (_get_xml_text(node, "dealDay", "일") or "01").zfill(2)

        trades.append(
            {
                "lawd_cd": lawd_cd,
                "deal_ym": f"{deal_year}{deal_month}",
                "deal_date": f"{deal_year}-{deal_month}-{deal_day}",
                "dong": _get_xml_text(node, "umdNm", "법정동"),
                "complex_name": _get_xml_text(node, "aptNm", "아파트"),
                "exclusive_area_m2": exclusive_area_m2,
                "floor": floor,
                "deal_price": deal_price,
                "dealing_gbn": dealing_gbn,
                "cdeal_day": cdeal_day,
            }
        )

    return trades, total_count


class MolitTradeClient:
    """국토부 아파트 매매 실거래가 API 클라이언트 및 월별 로컬 JSON 캐시 관리자."""

    def __init__(
        self,
        cache_dir: str | Path,
        lawd_cd: str = DEFAULT_LAWD_CD,
        api_key: Optional[str] = None,
        env_path: Optional[str | Path] = None,
        timeout: int = 15,
    ) -> None:
        if env_path is not None:
            load_dotenv(dotenv_path=env_path)
        else:
            load_dotenv()

        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.lawd_cd = str(lawd_cd)
        self._api_key = (api_key if api_key is not None else os.getenv("MOLIT_API_KEY", "")).strip()
        self.timeout = timeout

    def _cache_path(self, deal_ym: str) -> Path:
        return self.cache_dir / f"molit_{deal_ym}.json"

    def _load_cache(self, deal_ym: str) -> Optional[List[Dict[str, Any]]]:
        path = self._cache_path(deal_ym)
        if not path.exists():
            return None
        with path.open("r", encoding="utf-8") as f:
            raw_items = json.load(f)
        return [item for item in raw_items if is_valid_trade(item)]

    def _save_cache(self, deal_ym: str, trades: List[Dict[str, Any]]) -> Path:
        path = self._cache_path(deal_ym)
        with path.open("w", encoding="utf-8") as f:
            json.dump(trades, f, ensure_ascii=False, indent=2)
        return path

    def fetch_month_from_api(self, deal_ym: str) -> List[Dict[str, Any]]:
        """지정 월(YYYYMM)의 실거래가 전체 페이지를 국토부 API에서 조회한다."""
        if not self._api_key:
            raise ValueError(
                "MOLIT_API_KEY가 설정되지 않았습니다. .env에 Decoding 키를 설정하거나 offline 모드를 사용하세요."
            )

        all_trades: List[Dict[str, Any]] = []
        page_no = 1
        num_of_rows = 1000

        while True:
            url = build_molit_request_url(
                service_key=self._api_key,
                lawd_cd=self.lawd_cd,
                deal_ym=deal_ym,
                page_no=page_no,
                num_of_rows=num_of_rows,
            )
            try:
                response = requests.get(url, timeout=self.timeout)
                response.raise_for_status()
            except requests.RequestException as exc:
                # API 키가 포함된 URL이 예외 체인에 노출되지 않도록 from None 사용
                raise RuntimeError(
                    f"국토부 API 호출 실패 (LAWD_CD={self.lawd_cd}, DEAL_YMD={deal_ym}, "
                    f"page={page_no}, error={type(exc).__name__})"
                ) from None

            trades, total_count = parse_molit_xml(response.text, self.lawd_cd, deal_ym)
            all_trades.extend(trades)

            if total_count <= page_no * num_of_rows or total_count == 0:
                break
            page_no += 1

        return all_trades

    def fetch_recent_trades(
        self,
        reference_date: Optional[date] = None,
        months: int = 6,
        offline: bool = False,
        refresh_cache: bool = False,
    ) -> List[Dict[str, Any]]:
        """최근 N개월 실거래가를 캐시 우선 정책으로 수집한다."""
        ref = reference_date or date.today()
        current_ym = f"{ref.year:04d}{ref.month:02d}"
        target_months = get_recent_months(ref, months=months)

        collected: List[Dict[str, Any]] = []
        for deal_ym in target_months:
            is_completed_month = deal_ym < current_ym
            cached = self._load_cache(deal_ym)

            if is_completed_month and cached is not None and not refresh_cache:
                logger.info("캐시 적중 (완료월 %s): %d건 로드", deal_ym, len(cached))
                collected.extend(cached)
                continue

            if offline or not self._api_key:
                if cached is not None:
                    mode_label = "오프라인" if offline else "API 키 미설정 폴백"
                    logger.info("%s 캐시 로드 (%s): %d건", mode_label, deal_ym, len(cached))
                    collected.extend(cached)
                else:
                    logger.warning("캐시 파일 없음 (건너뜀): molit_%s.json", deal_ym)
                continue

            logger.info("국토부 API 호출 중 (LAWD_CD=%s, DEAL_YMD=%s)", self.lawd_cd, deal_ym)
            fetched = self.fetch_month_from_api(deal_ym)
            self._save_cache(deal_ym, fetched)
            logger.info("국토부 API 수집 및 캐시 저장 완료 (%s): %d건", deal_ym, len(fetched))
            collected.extend(fetched)

        return collected
