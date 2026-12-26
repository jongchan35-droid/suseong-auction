from __future__ import annotations

import csv
import json
import logging
import random
import re
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
COURTAUCTION_SEARCH_URL = (
    "https://www.courtauction.go.kr/pgj/index.on?w2xPath=/pgj/ui/pgj100/PGJ151F00.xml"
)
CHROME_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

CSV_COLUMNS = [
    "사건번호",
    "법정동",
    "단지명",
    "전용면적",
    "감정가",
    "최저매각가격",
    "감정가대비비율",
    "유찰횟수",
    "매각기일",
    "특이사항",
]

# 대법원 법원경매정보(WebSquare) 실측 셀렉터
SELECTORS = {
    "popup_close": ".w2window .w2window_close",
    "radio_address_jibun": "#mf_wfm_mainFrame_rad_rletSrchBtn_input_1",
    "radio_address_jibun_label": 'label[for="mf_wfm_mainFrame_rad_rletSrchBtn_input_1"]',
    "select_sido": "#mf_wfm_mainFrame_sbx_rletAdongSdS",
    "select_sgg": "#mf_wfm_mainFrame_sbx_rletAdongSggS",
    "select_lcl": "#mf_wfm_mainFrame_sbx_rletLclLst",
    "select_mcl": "#mf_wfm_mainFrame_sbx_rletMclLst",
    "select_scl": "#mf_wfm_mainFrame_sbx_rletSclLst",
    "input_date_end": "#mf_wfm_mainFrame_cal_rletPerdEnd_input",
    "btn_search": "#mf_wfm_mainFrame_btn_gdsDtlSrch",
    "total_count": "#mf_wfm_mainFrame_gna_srhcTitle_3_spn_srchCtt",
    "select_page_size": "#mf_wfm_mainFrame_sbx_pageSize",
    "grid_cell_prefix": "#mf_wfm_mainFrame_grd_gdsDtlSrchResult_cell_",
    "page_num_prefix": "#mf_wfm_mainFrame_pgl_gdsDtlSrchPage_page_",
    "page_next_block_btn": "#mf_wfm_mainFrame_pgl_gdsDtlSrchPage_next_btn button",
}


# ---------------------------------------------------------------------------
# 파싱 유틸리티 (실측 DOM 텍스트 기반)
# ---------------------------------------------------------------------------
def parse_case_no(raw_text: str) -> str:
    """사건번호 셀 텍스트에서 'YYYY타경NNNNN'을 추출한다."""
    text = re.sub(r"\s+", " ", (raw_text or "").strip())
    match = re.search(r"\d{4}타경\d+", text)
    if match:
        return match.group(0)
    return text.replace(" ", "")


def _clean_complex_name(raw_name: str) -> str:
    """단지명 문자열에서 동/층/호수 및 잔여 특수문자를 제거한다."""
    name = (raw_name or "").strip()
    # 괄호 안 부가 텍스트 제거
    name = re.sub(r"\([^)]*\)", "", name)
    # '103동', '제103동', '가동', 'A동', '15층', '1509호' 이후 제거 (단, '1단지' 등은 보존)
    name = re.split(
        r"\s+(?:제?\d+동|\d+층|\d+호|[가-힣A-Za-z]동\b|지하\d*층)",
        name,
        maxsplit=1,
    )[0]
    name = re.sub(r"\s+", " ", name).strip(" ,.-/")
    return name


def parse_address_and_area(
    raw_text: str,
    fallback_dong: str = "",
    fallback_complex: str = "",
) -> Dict[str, Any]:
    """소재지 및 내역 셀 텍스트에서 법정동, 단지명, 전용면적(㎡), 층수를 추출한다."""
    text = (raw_text or "").strip()

    # 1. 전용면적 (대괄호 내 우선, 없으면 전체 검색)
    bracket_match = re.search(r"\[([^\]]+)\]", text, flags=re.S)
    area_scope = bracket_match.group(1) if bracket_match else text
    area_match = re.search(r"(\d+(?:\.\d+)?)\s*㎡", area_scope)
    if not area_match:
        area_match = re.search(r"(\d+(?:\.\d+)?)\s*㎡", text)
    exclusive_area_m2 = round(float(area_match.group(1)), 2) if area_match else 0.0

    # 2. 층수
    addr_part = text.split("[", 1)[0].replace("\n", " ").strip()
    addr_part = re.sub(r"\s+", " ", addr_part)
    floor_match = re.search(r"(\d+)\s*층", addr_part)
    floor = int(floor_match.group(1)) if floor_match else 0

    dong = ""
    complex_name = ""

    # 패턴 A: 도로명주소 + 괄호 '(지산동,지산타운)' 또는 '(범어동, 범어센트럴푸르지오)'
    paren_match = re.search(
        r"\(\s*([가-힣0-9]+(?:동|가|읍|면))\s*,\s*([^)]+)\)",
        addr_part,
    )
    if paren_match:
        dong = paren_match.group(1).strip()
        complex_name = _clean_complex_name(paren_match.group(2))
    else:
        # 패턴 B: 지번주소 '대구광역시 수성구 황금동 365 캐슬골드파크 1516동 17층1702호'
        jibun_match = re.search(
            r"(?:수성구|[가-힣]+(?:구|군|시))\s+([가-힣0-9]+(?:동|가|읍|면))\s+(?:산\s*)?\d+(?:-\d+)?\s+(.+)",
            addr_part,
        )
        if jibun_match:
            dong = jibun_match.group(1).strip()
            complex_name = _clean_complex_name(jibun_match.group(2))
        else:
            dong_only = re.search(r"([가-힣0-9]+(?:동|가|읍|면))\b", addr_part)
            if dong_only:
                dong = dong_only.group(1).strip()

    if not dong and fallback_dong:
        dong = fallback_dong.strip()
    if not complex_name and fallback_complex:
        complex_name = _clean_complex_name(fallback_complex)

    return {
        "dong": dong,
        "complex_name": complex_name,
        "exclusive_area_m2": exclusive_area_m2,
        "floor": floor,
    }


def parse_price_int(raw_text: str) -> int:
    """금액 문자열의 첫 줄에서 원 단위 정수를 추출한다."""
    first_line = (raw_text or "").strip().splitlines()[0] if (raw_text or "").strip() else ""
    digits = re.sub(r"[^\d]", "", first_line)
    return int(digits) if digits else 0


def parse_min_bid_and_ratio(raw_text: str, appraisal_price: int = 0) -> Tuple[int, int]:
    """최저매각가격 셀('343,700,000\\n(70%)')에서 (최저매각가격, 감정가대비비율%)을 추출한다."""
    min_bid = parse_price_int(raw_text)
    ratio_match = re.search(r"\((\d+)\s*%\)", raw_text or "")
    if ratio_match:
        ratio = int(ratio_match.group(1))
    elif appraisal_price > 0 and min_bid > 0:
        ratio = int(round((min_bid / appraisal_price) * 100))
    else:
        ratio = 0
    return min_bid, ratio


def parse_fail_count(raw_text: str) -> int:
    """진행상태 셀('신건', '유찰 1회', '유찰 12회')에서 유찰횟수 정수를 추출한다."""
    text = (raw_text or "").strip()
    if "신건" in text:
        return 0
    match = re.search(r"유찰\s*(\d+)\s*회", text)
    if match:
        return int(match.group(1))
    return 0


def parse_sale_date(raw_text: str) -> str:
    """담당계/매각기일 셀('경매11계\\n2027.01.08')에서 'YYYY-MM-DD'를 추출한다."""
    match = re.search(r"(\d{4})[.\-/](\d{2})[.\-/](\d{2})", raw_text or "")
    if match:
        return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
    return ""


def parse_remarks(raw_text: str) -> str:
    """비고/특이사항 텍스트를 정규화하고 비어 있으면 '없음'을 반환한다."""
    cleaned = re.sub(r"\s+", " ", (raw_text or "").strip())
    return cleaned if cleaned else "없음"


def build_korean_record_from_cells(
    cell_case: str,
    cell_address: str,
    cell_remarks: str,
    cell_appraisal: str,
    cell_sale_date: str,
    cell_min_bid: str,
    cell_status: str,
    fallback_dong: str = "",
    fallback_complex: str = "",
) -> Tuple[Dict[str, Any], int]:
    """그리드 셀 원문 텍스트로부터 10개 필수 컬럼 레코드와 층수를 생성한다."""
    case_no = parse_case_no(cell_case)
    parsed_addr = parse_address_and_area(
        cell_address,
        fallback_dong=fallback_dong,
        fallback_complex=fallback_complex,
    )
    appraisal_price = parse_price_int(cell_appraisal)
    min_bid_price, ratio_pct = parse_min_bid_and_ratio(cell_min_bid, appraisal_price)
    fail_count = parse_fail_count(cell_status)
    sale_date = parse_sale_date(cell_sale_date)
    remarks = parse_remarks(cell_remarks)

    record = {
        "사건번호": case_no,
        "법정동": parsed_addr["dong"],
        "단지명": parsed_addr["complex_name"],
        "전용면적": parsed_addr["exclusive_area_m2"],
        "감정가": appraisal_price,
        "최저매각가격": min_bid_price,
        "감정가대비비율": ratio_pct,
        "유찰횟수": fail_count,
        "매각기일": sale_date,
        "특이사항": remarks,
    }
    return record, parsed_addr["floor"]


def normalize_korean_record_to_pipeline_item(
    record: Dict[str, Any],
    floor: int = 0,
    property_type: str = "아파트",
) -> Dict[str, Any]:
    """한국어 10개 컬럼 레코드를 matcher.py/scorer.py 표준 스키마로 변환한다."""
    remarks = str(record.get("특이사항") or "없음").strip()
    is_share = "지분매각" in remarks or "지분" in remarks
    sale_type = "지분매각" if is_share else "일반매각"

    special_rights: List[str] = []
    if remarks and remarks != "없음":
        special_rights = [
            part.strip() for part in re.split(r"[,;/|]", remarks) if part.strip()
        ]

    return {
        "case_no": str(record.get("사건번호") or "").strip(),
        "dong": str(record.get("법정동") or "").strip(),
        "complex_name": str(record.get("단지명") or "").strip(),
        "exclusive_area_m2": float(record.get("전용면적") or 0.0),
        "floor": int(floor),
        "appraisal_price": int(record.get("감정가") or 0),
        "min_bid_price": int(record.get("최저매각가격") or 0),
        "min_bid_ratio_pct": int(record.get("감정가대비비율") or 0),
        "fail_count": int(record.get("유찰횟수") or 0),
        "sale_date": str(record.get("매각기일") or "").strip(),
        "sale_type": sale_type,
        "special_rights": special_rights,
        "notes": "" if remarks == "없음" else remarks,
        "property_type": property_type,
    }


def save_crawled_outputs(
    korean_records: List[Dict[str, Any]],
    output_dir: str | Path = PROJECT_ROOT / "data" / "input",
) -> Tuple[Path, Path]:
    """수집된 10개 필수 컬럼 데이터를 CSV와 JSON으로 저장한다."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "latest_auction.csv"
    json_path = out_dir / "latest_auction.json"

    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in korean_records:
            writer.writerow({col: row.get(col, "") for col in CSV_COLUMNS})

    with json_path.open("w", encoding="utf-8") as f:
        json.dump(korean_records, f, ensure_ascii=False, indent=2)

    return csv_path, json_path


# ---------------------------------------------------------------------------
# Playwright 대법원 법원경매정보 자동 크롤러
# ---------------------------------------------------------------------------
def _human_delay(min_sec: float = 1.5, max_sec: float = 3.0) -> None:
    time.sleep(random.uniform(min_sec, max_sec))


def _save_debug_artifacts(page: Any, log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    screenshot_path = log_dir / "crawl_error.png"
    html_path = log_dir / "crawl_error.html"
    try:
        page.screenshot(path=str(screenshot_path), full_page=True)
        logger.error("크롤링 오류 스크린샷 저장: %s", screenshot_path)
    except Exception as shot_err:
        logger.error("오류 스크린샷 저장 실패: %s", shot_err)
    try:
        html_path.write_text(page.content(), encoding="utf-8")
        logger.error("크롤링 오류 HTML 저장: %s", html_path)
    except Exception as html_err:
        logger.error("오류 HTML 저장 실패: %s", html_err)


def _dismiss_popups(page: Any) -> None:
    """초기 지연 공지 팝업 모달을 모두 닫는다."""
    close_buttons = page.locator(SELECTORS["popup_close"])
    count = close_buttons.count()
    for idx in range(count):
        btn = close_buttons.nth(idx)
        if btn.is_visible():
            try:
                btn.click(timeout=3000)
                time.sleep(0.3)
            except Exception:
                pass


def _wait_select_has_option(page: Any, selector: str, option_label: str, timeout_ms: int = 15000) -> None:
    page.wait_for_function(
        """([sel, label]) => {
            const el = document.querySelector(sel);
            if (!el) return false;
            return Array.from(el.options).some(opt => (opt.textContent || '').trim() === label);
        }""",
        arg=[selector, option_label],
        timeout=timeout_ms,
    )


def _read_current_page_rows(
    page: Any,
    api_rows_fallback: List[Dict[str, Any]],
) -> List[Tuple[Dict[str, Any], int]]:
    """현재 결과 페이지의 WebSquare 그리드 셀을 순회하여 레코드를 파싱한다."""
    rows: List[Tuple[Dict[str, Any], int]] = []
    idx = 0
    while True:
        case_loc = page.locator(f"{SELECTORS['grid_cell_prefix']}{idx}_1")
        if case_loc.count() == 0:
            break
        case_text = case_loc.inner_text().strip()
        if not case_text:
            break

        addr_text = page.locator(f"{SELECTORS['grid_cell_prefix']}{idx}_3").inner_text()
        remarks_text = page.locator(f"{SELECTORS['grid_cell_prefix']}{idx}_5").inner_text()
        appraisal_text = page.locator(f"{SELECTORS['grid_cell_prefix']}{idx}_6").inner_text()
        sale_date_text = page.locator(f"{SELECTORS['grid_cell_prefix']}{idx}_7").inner_text()
        min_bid_text = page.locator(f"{SELECTORS['grid_cell_prefix']}{idx}_9").inner_text()
        status_text = page.locator(f"{SELECTORS['grid_cell_prefix']}{idx}_10").inner_text()

        fb_dong = ""
        fb_complex = ""
        if idx < len(api_rows_fallback):
            fb_dong = str(api_rows_fallback[idx].get("hjguDong") or "")
            fb_complex = str(api_rows_fallback[idx].get("buldNm") or "")

        record, floor = build_korean_record_from_cells(
            cell_case=case_text,
            cell_address=addr_text,
            cell_remarks=remarks_text,
            cell_appraisal=appraisal_text,
            cell_sale_date=sale_date_text,
            cell_min_bid=min_bid_text,
            cell_status=status_text,
            fallback_dong=fb_dong,
            fallback_complex=fb_complex,
        )
        rows.append((record, floor))
        idx += 1

    return rows


def crawl_courtauction_suseong(
    headless: bool = True,
    output_dir: str | Path = PROJECT_ROOT / "data" / "input",
    log_dir: str | Path = PROJECT_ROOT / "logs",
    page_size: int = 40,
    days: Optional[int] = None,
    timeout_ms: int = 20000,
) -> List[Dict[str, Any]]:
    """Playwright로 대법원 법원경매정보에서 대구 수성구 아파트 진행 물건을 전체 수집한다."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "playwright가 설치되지 않았습니다. 'pip install playwright && playwright install chromium'을 실행하세요."
        ) from exc

    logger.info(
        "대법원 법원경매정보 크롤링 시작 (대구광역시 수성구 아파트, headless=%s, page_size=%d)",
        headless,
        page_size,
    )

    latest_api_rows: List[Dict[str, Any]] = []
    korean_records: List[Dict[str, Any]] = []
    pipeline_items: List[Dict[str, Any]] = []
    seen_keys: set[Tuple[str, str, float, int]] = set()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(
            user_agent=CHROME_USER_AGENT,
            viewport={"width": 1440, "height": 900},
            locale="ko-KR",
        )
        page = context.new_page()
        page.set_default_timeout(timeout_ms)

        def _capture_search_response(response: Any) -> None:
            if "searchControllerMain.on" in response.url and response.status == 200:
                try:
                    payload = response.json()
                    rows = (payload.get("data") or {}).get("dlt_srchResult")
                    if isinstance(rows, list):
                        latest_api_rows.clear()
                        latest_api_rows.extend(rows)
                except Exception:
                    pass

        page.on("response", _capture_search_response)

        try:
            # 1. 물건상세검색 화면 진입
            page.goto(COURTAUCTION_SEARCH_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector(SELECTORS["radio_address_jibun"], state="visible", timeout=timeout_ms)
            _human_delay(1.5, 2.5)
            _dismiss_popups(page)

            # 2. 소재지(지번주소) 선택 -> 대구광역시 -> 수성구
            page.locator(SELECTORS["radio_address_jibun_label"]).click()
            page.wait_for_selector(SELECTORS["select_sido"], state="visible", timeout=timeout_ms)
            _human_delay(1.5, 2.5)

            _wait_select_has_option(page, SELECTORS["select_sido"], "대구광역시", timeout_ms)
            page.locator(SELECTORS["select_sido"]).select_option(label="대구광역시")
            _wait_select_has_option(page, SELECTORS["select_sgg"], "수성구", timeout_ms)
            _human_delay(1.5, 2.5)
            page.locator(SELECTORS["select_sgg"]).select_option(label="수성구")

            # 3. 물건용도: 건물 -> 주거용건물 -> 아파트
            _human_delay(1.5, 2.5)
            _wait_select_has_option(page, SELECTORS["select_lcl"], "건물", timeout_ms)
            page.locator(SELECTORS["select_lcl"]).select_option(label="건물")
            _wait_select_has_option(page, SELECTORS["select_mcl"], "주거용건물", timeout_ms)
            _human_delay(1.5, 2.5)
            page.locator(SELECTORS["select_mcl"]).select_option(label="주거용건물")
            _wait_select_has_option(page, SELECTORS["select_scl"], "아파트", timeout_ms)
            _human_delay(1.5, 2.5)
            page.locator(SELECTORS["select_scl"]).select_option(label="아파트")

            # 선택적 매각기일 종료일 확장
            if days is not None and days > 0:
                end_dt = (date.today() + timedelta(days=int(days))).strftime("%Y.%m.%d")
                end_input = page.locator(SELECTORS["input_date_end"])
                end_input.fill("")
                end_input.fill(end_dt)

            # 4. 검색 버튼 클릭 및 결과 대기
            _human_delay(1.5, 3.0)
            _dismiss_popups(page)
            page.locator(SELECTORS["btn_search"]).click()
            page.wait_for_selector(SELECTORS["total_count"], state="visible", timeout=timeout_ms)
            _human_delay(1.5, 2.5)

            total_text = page.locator(SELECTORS["total_count"]).inner_text().strip()
            total_match = re.search(r"(\d+)", total_text.replace(",", ""))
            total_count = int(total_match.group(1)) if total_match else 0
            logger.info("대법원 경매 검색 결과 총 물건수: %d건 (%s)", total_count, total_text)

            if total_count == 0:
                save_crawled_outputs([], output_dir=output_dir)
                return []

            # 5. 페이지당 표시 건수 확장 (기본 40건)
            if page_size in (10, 20, 30, 40) and page_size != 10:
                ps_loc = page.locator(SELECTORS["select_page_size"])
                if ps_loc.count() > 0 and ps_loc.is_visible():
                    ps_loc.select_option(label=str(page_size))
                    _human_delay(1.8, 3.0)

            # 6. 페이지네이션 순회
            current_page = 1
            while True:
                page.wait_for_selector(f"{SELECTORS['grid_cell_prefix']}0_1", state="visible", timeout=timeout_ms)
                page_rows = _read_current_page_rows(page, latest_api_rows)
                logger.info("페이지 %d 수집 완료: %d건", current_page, len(page_rows))

                for rec, floor in page_rows:
                    dedup_key = (
                        rec["사건번호"],
                        rec["단지명"],
                        float(rec["전용면적"]),
                        int(rec["최저매각가격"]),
                    )
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)
                    korean_records.append(rec)
                    pipeline_items.append(normalize_korean_record_to_pipeline_item(rec, floor=floor))

                if len(korean_records) >= total_count:
                    break

                # 다음 페이지 이동 시도
                next_page_num = current_page + 1
                next_page_loc = page.locator(f"{SELECTORS['page_num_prefix']}{next_page_num}")
                if next_page_loc.count() > 0 and next_page_loc.is_visible():
                    prev_first = page.locator(f"{SELECTORS['grid_cell_prefix']}0_1").inner_text()
                    _human_delay(1.5, 3.0)
                    next_page_loc.click()
                    try:
                        page.wait_for_function(
                            """([sel, prev]) => {
                                const el = document.querySelector(sel);
                                return el && el.innerText.trim() !== prev.trim();
                            }""",
                            arg=[f"{SELECTORS['grid_cell_prefix']}0_1", prev_first],
                            timeout=10000,
                        )
                    except Exception:
                        _human_delay(1.5, 2.5)
                    current_page = next_page_num
                    continue

                # 현재 10페이지 블록 끝 -> 다음 블록 이동
                next_block_loc = page.locator(SELECTORS["page_next_block_btn"])
                if next_block_loc.count() > 0 and next_block_loc.is_visible() and next_block_loc.is_enabled():
                    prev_first = page.locator(f"{SELECTORS['grid_cell_prefix']}0_1").inner_text()
                    _human_delay(1.5, 3.0)
                    next_block_loc.click()
                    _human_delay(1.8, 3.0)
                    new_first = page.locator(f"{SELECTORS['grid_cell_prefix']}0_1").inner_text()
                    if new_first.strip() == prev_first.strip():
                        break
                    current_page = next_page_num
                    continue

                break

            csv_path, json_path = save_crawled_outputs(korean_records, output_dir=output_dir)
            logger.info(
                "대법원 경매 크롤링 저장 완료: 총 %d건 -> %s, %s",
                len(korean_records),
                csv_path,
                json_path,
            )
            return pipeline_items

        except Exception as exc:
            logger.error("대법원 경매 크롤링 중 오류 발생: %s", exc)
            _save_debug_artifacts(page, Path(log_dir))
            raise
        finally:
            context.close()
            browser.close()


# ---------------------------------------------------------------------------
# 더미 & CSV 로더 (한국어 10개 컬럼 + 기존 영문 컬럼 모두 지원)
# ---------------------------------------------------------------------------
def load_dummy_auctions() -> List[Dict[str, Any]]:
    """검증용 수성구 실제 단지명 및 제외 조건이 포함된 더미 경매 데이터 10건을 반환한다."""
    return [
        {
            "case_no": "2026타경10001",
            "dong": "신매동",
            "complex_name": "시지효성백년가약1단지",
            "exclusive_area_m2": 84.95,
            "floor": 12,
            "appraisal_price": 560000000,
            "min_bid_price": 358000000,
            "fail_count": 2,
            "sale_date": "2027-01-12",
            "sale_type": "일반매각",
            "special_rights": [],
            "property_type": "아파트",
        },
        {
            "case_no": "2026타경10002",
            "dong": "범어동",
            "complex_name": "범어동 유림노르웨이숲",
            "exclusive_area_m2": 84.88,
            "floor": 9,
            "appraisal_price": 820000000,
            "min_bid_price": 574000000,
            "fail_count": 1,
            "sale_date": "2027-01-14",
            "sale_type": "일반매각",
            "special_rights": [],
            "property_type": "아파트",
        },
        {
            "case_no": "2026타경10003",
            "dong": "두산동",
            "complex_name": "수성에스케이리더스뷰",
            "exclusive_area_m2": 110.50,
            "floor": 22,
            "appraisal_price": 1250000000,
            "min_bid_price": 875000000,
            "fail_count": 1,
            "sale_date": "2027-01-19",
            "sale_type": "일반매각",
            "special_rights": [],
            "property_type": "아파트",
        },
        {
            "case_no": "2026타경10004",
            "dong": "범어동",
            "complex_name": "범어 센트럴 푸르지오",
            "exclusive_area_m2": 84.92,
            "floor": 15,
            "appraisal_price": 1050000000,
            "min_bid_price": 840000000,
            "fail_count": 0,
            "sale_date": "2027-01-21",
            "sale_type": "일반매각",
            "special_rights": [],
            "property_type": "아파트",
        },
        {
            "case_no": "2026타경10005",
            "dong": "황금동",
            "complex_name": "수성롯데캐슬더퍼스트아파트",
            "exclusive_area_m2": 84.72,
            "floor": 7,
            "appraisal_price": 750000000,
            "min_bid_price": 600000000,
            "fail_count": 1,
            "sale_date": "2027-01-22",
            "sale_type": "일반매각",
            "special_rights": [],
            "property_type": "아파트",
        },
        {
            "case_no": "2026타경10006",
            "dong": "만촌동",
            "complex_name": "만촌삼정그린코아에듀파크",
            "exclusive_area_m2": 84.98,
            "floor": 5,
            "appraisal_price": 780000000,
            "min_bid_price": 741000000,
            "fail_count": 0,
            "sale_date": "2027-01-25",
            "sale_type": "일반매각",
            "special_rights": [],
            "property_type": "아파트",
        },
        {
            "case_no": "2026타경10007",
            "dong": "지산동",
            "complex_name": "지산현대타운",
            "exclusive_area_m2": 76.20,
            "floor": 4,
            "appraisal_price": 380000000,
            "min_bid_price": 266000000,
            "fail_count": 1,
            "sale_date": "2027-01-26",
            "sale_type": "일반매각",
            "special_rights": [],
            "property_type": "아파트",
        },
        {
            "case_no": "2026타경10008",
            "dong": "범어동",
            "complex_name": "힐스테이트범어",
            "exclusive_area_m2": 84.90,
            "floor": 10,
            "appraisal_price": 1100000000,
            "min_bid_price": 550000000,
            "fail_count": 2,
            "sale_date": "2027-01-28",
            "sale_type": "지분매각",
            "special_rights": [],
            "property_type": "아파트",
        },
        {
            "case_no": "2026타경10009",
            "dong": "지산동",
            "complex_name": "지산화성파크드림",
            "exclusive_area_m2": 49.85,
            "floor": 6,
            "appraisal_price": 290000000,
            "min_bid_price": 203000000,
            "fail_count": 1,
            "sale_date": "2027-01-29",
            "sale_type": "일반매각",
            "special_rights": [],
            "property_type": "아파트",
        },
        {
            "case_no": "2026타경10010",
            "dong": "두산동",
            "complex_name": "수성SK리더스뷰",
            "exclusive_area_m2": 84.95,
            "floor": 18,
            "appraisal_price": 950000000,
            "min_bid_price": 465000000,
            "fail_count": 3,
            "sale_date": "2027-02-02",
            "sale_type": "일반매각",
            "special_rights": ["선순위임차인"],
            "property_type": "아파트",
        },
    ]


def _parse_int(value: Any, default: int = 0) -> int:
    if value is None:
        return default
    cleaned = str(value).replace(",", "").strip()
    if not cleaned:
        return default
    return int(float(cleaned))


def _parse_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    cleaned = str(value).replace(",", "").strip()
    if not cleaned:
        return default
    return float(cleaned)


def _parse_special_rights(raw: Any) -> List[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    text = str(raw).strip()
    if not text or text == "없음":
        return []
    delimiter = ";" if ";" in text else "|" if "|" in text else ","
    return [part.strip() for part in text.split(delimiter) if part.strip()]


def load_csv_auctions(csv_path: str | Path) -> List[Dict[str, Any]]:
    """수동/크롤링 CSV(한국어 10개 컬럼 또는 영문 컬럼)에서 경매 물건 목록을 로드한다."""
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"경매 CSV 파일을 찾을 수 없습니다: {path}")

    rows: List[Dict[str, str]] = []
    last_error: Optional[Exception] = None
    for encoding in ("utf-8-sig", "cp949", "utf-8"):
        try:
            with path.open("r", encoding=encoding, newline="") as f:
                reader = csv.DictReader(f)
                rows = list(reader)
            break
        except UnicodeDecodeError as exc:
            last_error = exc
    else:
        raise ValueError(f"CSV 인코딩을 해석할 수 없습니다: {path}") from last_error

    if not rows:
        return []

    headers = set(rows[0].keys())
    korean_required = {"사건번호", "법정동", "단지명", "전용면적", "감정가", "최저매각가격"}
    english_required = {
        "case_no",
        "dong",
        "complex_name",
        "exclusive_area_m2",
        "appraisal_price",
        "min_bid_price",
    }

    if korean_required.issubset(headers):
        items: List[Dict[str, Any]] = []
        for row in rows:
            korean_rec = {
                "사건번호": (row.get("사건번호") or "").strip(),
                "법정동": (row.get("법정동") or "").strip(),
                "단지명": (row.get("단지명") or "").strip(),
                "전용면적": _parse_float(row.get("전용면적")),
                "감정가": _parse_int(row.get("감정가")),
                "최저매각가격": _parse_int(row.get("최저매각가격")),
                "감정가대비비율": _parse_int(row.get("감정가대비비율")),
                "유찰횟수": _parse_int(row.get("유찰횟수")),
                "매각기일": (row.get("매각기일") or "").strip(),
                "특이사항": parse_remarks(row.get("특이사항") or ""),
            }
            items.append(normalize_korean_record_to_pipeline_item(korean_rec))
        return items

    if english_required.issubset(headers):
        items = []
        for row in rows:
            items.append(
                {
                    "case_no": (row.get("case_no") or "").strip(),
                    "dong": (row.get("dong") or "").strip(),
                    "complex_name": (row.get("complex_name") or "").strip(),
                    "exclusive_area_m2": _parse_float(row.get("exclusive_area_m2")),
                    "floor": _parse_int(row.get("floor"), default=0),
                    "appraisal_price": _parse_int(row.get("appraisal_price")),
                    "min_bid_price": _parse_int(row.get("min_bid_price")),
                    "fail_count": _parse_int(row.get("fail_count"), default=0),
                    "sale_date": (row.get("sale_date") or "").strip(),
                    "sale_type": (row.get("sale_type") or "일반매각").strip(),
                    "special_rights": _parse_special_rights(row.get("special_rights")),
                    "property_type": (row.get("property_type") or "아파트").strip(),
                }
            )
        return items

    raise ValueError(
        f"지원하지 않는 CSV 컬럼 구성입니다. 발견된 헤더: {sorted(headers)}"
    )


def load_auctions(
    source: str = "dummy",
    path: Optional[str | Path] = None,
    csv_path: Optional[str | Path] = None,
    headless: bool = True,
    output_dir: str | Path = PROJECT_ROOT / "data" / "input",
    log_dir: str | Path = PROJECT_ROOT / "logs",
    page_size: int = 40,
    days: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """소스 유형('crawl', 'csv', 'dummy')에 따라 경매 물건 데이터를 로드한다."""
    normalized = source.strip().lower()
    if normalized == "crawl":
        return crawl_courtauction_suseong(
            headless=headless,
            output_dir=output_dir,
            log_dir=log_dir,
            page_size=page_size,
            days=days,
        )
    if normalized == "csv":
        target_path = path or csv_path
        if not target_path:
            raise ValueError("CSV 소스를 사용하려면 path 또는 csv_path를 지정해야 합니다.")
        return load_csv_auctions(target_path)
    if normalized == "dummy":
        return load_dummy_auctions()
    raise ValueError(f"지원하지 않는 경매 데이터 소스입니다: {source}")
