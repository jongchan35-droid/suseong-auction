from __future__ import annotations

import re
import statistics
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from rapidfuzz import fuzz


def normalize_dong(dong: str) -> str:
    """법정동명을 비교 가능한 형태로 정규화한다."""
    return re.sub(r"\s+", "", (dong or "").strip())


def resolve_complex_alias(complex_name: str, alias_map: Dict[str, str]) -> Tuple[str, bool]:
    """alias_map을 우선 적용해 국토부 기준 단지명으로 변환한다."""
    raw = (complex_name or "").strip()
    if raw in alias_map:
        return alias_map[raw], True
    compact = re.sub(r"\s+", "", raw)
    for src, dst in alias_map.items():
        if re.sub(r"\s+", "", src) == compact:
            return dst, True
    return raw, False


def normalize_complex_name(complex_name: str, dong: str = "") -> str:
    """단지명 유사도 비교를 위해 공백, 괄호, 법정동 접두사, 아파트 접미사를 정규화한다."""
    name = (complex_name or "").strip()
    # 괄호 안 부가 설명 제거
    name = re.sub(r"\([^)]*\)", "", name)
    name = re.sub(r"\[[^\]]*\]", "", name)

    clean_dong = normalize_dong(dong)
    if clean_dong:
        # '범어동 유림노르웨이숲' 등에서 선두 법정동 제거
        name = re.sub(rf"^{re.escape(clean_dong)}\s*", "", name)

    # 아파트/APT 접미사 제거
    name = re.sub(r"(아파트|APT|apt)$", "", name.strip())
    # 공백 및 특수문자 제거, 영문 대문자 통일
    name = re.sub(r"[^0-9A-Za-z가-힣]", "", name).upper()
    return name


def compute_name_similarity(name_a: str, name_b: str, dong: str = "") -> float:
    """정규화된 두 단지명 간의 rapidfuzz 유사도(0~100)를 계산한다."""
    norm_a = normalize_complex_name(name_a, dong=dong)
    norm_b = normalize_complex_name(name_b, dong=dong)
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 100.0
    return float(max(fuzz.ratio(norm_a, norm_b), fuzz.token_sort_ratio(norm_a, norm_b)))


def _parse_deal_date(deal_date_str: str) -> Optional[date]:
    try:
        return datetime.strptime(deal_date_str[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _subtract_months(ref: date, months: int) -> date:
    """기준일에서 N개월 전 날짜를 안전하게 계산한다."""
    year = ref.year
    month = ref.month - months
    while month <= 0:
        month += 12
        year -= 1
    # 월말 보정
    day = min(ref.day, 28)
    return date(year, month, day)


def match_auction_to_trades(
    auction_item: Dict[str, Any],
    trades: List[Dict[str, Any]],
    alias_map: Dict[str, str],
    matching_config: Optional[Dict[str, Any]] = None,
    reference_date: Optional[date] = None,
) -> Dict[str, Any]:
    """단일 경매 물건에 대해 실거래가를 매칭하고 기준 시세·할인율·근거 사례를 계산한다."""
    cfg = matching_config or {}
    similarity_threshold = float(cfg.get("similarity_threshold", 80))
    area_tolerance_m2 = float(cfg.get("area_tolerance_m2", 1.5))
    primary_months = int(cfg.get("primary_months", 3))
    min_primary_trades = int(cfg.get("min_primary_trades", 2))
    fallback_months = int(cfg.get("fallback_months", 6))
    max_evidence_trades = int(cfg.get("max_evidence_trades", 3))

    ref = reference_date or date.today()
    primary_cutoff = _subtract_months(ref, primary_months)
    fallback_cutoff = _subtract_months(ref, fallback_months)

    auction_dong = normalize_dong(auction_item.get("dong", ""))
    raw_complex_name = str(auction_item.get("complex_name", "")).strip()
    resolved_name, alias_applied = resolve_complex_alias(raw_complex_name, alias_map)
    auction_area = float(auction_item.get("exclusive_area_m2", 0.0))
    min_bid_price = int(auction_item.get("min_bid_price", 0))

    candidates: List[Tuple[Dict[str, Any], date, float]] = []
    for trade in trades:
        if normalize_dong(trade.get("dong", "")) != auction_dong:
            continue

        trade_area = float(trade.get("exclusive_area_m2", 0.0))
        if abs(trade_area - auction_area) > area_tolerance_m2:
            continue

        trade_name = str(trade.get("complex_name", "")).strip()
        similarity = compute_name_similarity(resolved_name, trade_name, dong=auction_dong)
        if similarity < similarity_threshold:
            continue

        deal_dt = _parse_deal_date(str(trade.get("deal_date", "")))
        if deal_dt is None or deal_dt < fallback_cutoff or deal_dt > ref:
            continue

        candidates.append((trade, deal_dt, similarity))

    # 최신 거래일 순 정렬
    candidates.sort(key=lambda pair: (pair[1], pair[2]), reverse=True)

    primary_matches = [pair for pair in candidates if pair[1] >= primary_cutoff]
    if len(primary_matches) >= min_primary_trades:
        selected = primary_matches
        price_basis = f"{primary_months}m_median"
    elif candidates:
        selected = candidates
        price_basis = f"{fallback_months}m_median"
    else:
        selected = []
        price_basis = "N/A"

    if selected:
        prices = [int(pair[0]["deal_price"]) for pair in selected]
        reference_price: Any = int(round(statistics.median(prices)))
        discount_rate: Any = (
            round((reference_price - min_bid_price) / reference_price * 100.0, 2)
            if reference_price > 0
            else "N/A"
        )
        matched_complex_name = str(selected[0][0].get("complex_name", resolved_name))
        best_similarity = round(max(pair[2] for pair in selected), 1)
    else:
        reference_price = "N/A"
        discount_rate = "N/A"
        matched_complex_name = resolved_name
        best_similarity = 0.0

    recent_evidence = [
        {
            "deal_date": pair[0]["deal_date"],
            "floor": int(pair[0].get("floor", 0)),
            "deal_price": int(pair[0]["deal_price"]),
            "exclusive_area_m2": float(pair[0]["exclusive_area_m2"]),
        }
        for pair in selected[:max_evidence_trades]
    ]

    enriched = dict(auction_item)
    enriched.update(
        {
            "resolved_complex_name": resolved_name,
            "matched_complex_name": matched_complex_name,
            "alias_applied": alias_applied,
            "match_similarity": best_similarity,
            "price_basis": price_basis,
            "matched_trade_count": len(selected),
            "reference_price": reference_price,
            "discount_rate": discount_rate,
            "recent_trades": recent_evidence,
        }
    )
    return enriched


def match_all_auctions(
    auction_items: List[Dict[str, Any]],
    trades: List[Dict[str, Any]],
    alias_map: Dict[str, str],
    matching_config: Optional[Dict[str, Any]] = None,
    reference_date: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """전체 경매 물건 리스트에 실거래가 매칭을 수행한다."""
    return [
        match_auction_to_trades(
            auction_item=item,
            trades=trades,
            alias_map=alias_map,
            matching_config=matching_config,
            reference_date=reference_date,
        )
        for item in auction_items
    ]
