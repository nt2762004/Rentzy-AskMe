"""
Helper trích xuất các ràng buộc kinh doanh (giá, size, màu, danh mục) từ tin nhắn tự nhiên cho Product Agent.
"""

import re
from typing import Any, Dict, Optional


def parse_user_constraints(text: Optional[str]) -> Dict[str, Any]:
    """Trích xuất nhanh các ràng buộc kinh doanh từ lời nhắn kèm theo của khách."""
    constraints: Dict[str, Any] = {
        "min_price": None,
        "max_price": None,
        "size": None,
        "color": None,
        "category": None,
    }

    if not text:
        return constraints

    lower = text.lower()

    # 1. Trích xuất ngân sách (VD: "300k - 500k", "dưới 500k", "trên 800k", "dưới 1 triệu", "<= 600.000")
    range_match = re.search(r"(\d+)\s*(?:k|nghìn|ngàn)?\s*[-–]\s*(\d+)\s*(?:k|nghìn|ngàn)", lower)
    if range_match:
        constraints["min_price"] = int(range_match.group(1)) * 1000
        constraints["max_price"] = int(range_match.group(2)) * 1000
    else:
        # Ngưỡng dưới: trên 800k, từ 500k, > 500k, >= 500k
        min_k_match = re.search(r"(?:trên|từ|>|>=)\s*(\d+)\s*(?:k|nghìn|ngàn)", lower)
        if min_k_match:
            constraints["min_price"] = int(min_k_match.group(1)) * 1000
        else:
            min_tr_match = re.search(r"(?:trên|từ|>|>=)\s*(\d+(?:\.\d+)?)\s*(?:tr|triệu)", lower)
            if min_tr_match:
                constraints["min_price"] = int(float(min_tr_match.group(1)) * 1000000)

        # Ngưỡng trên: dưới 500k, tầm 500k, khoảng 500k, < 500k, <= 500k
        price_k_match = re.search(r"(?:dưới|tầm|khoảng|<|<=)\s*(\d+)\s*(?:k|nghìn|ngàn)", lower)
        if price_k_match:
            constraints["max_price"] = int(price_k_match.group(1)) * 1000
        else:
            price_tr_match = re.search(r"(?:dưới|tầm|khoảng|<|<=)\s*(\d+(?:\.\d+)?)\s*(?:tr|triệu)", lower)
            if price_tr_match:
                constraints["max_price"] = int(float(price_tr_match.group(1)) * 1000000)

    # 2. Trích xuất Size (S, M, L, XL, F)
    size_match = re.search(r"\bsize\s*([smlfSMLF]|xl|XL)\b", lower)
    if size_match:
        constraints["size"] = size_match.group(1).upper()

    # 3. Trích xuất màu sắc phổ biến
    for c in ["đỏ", "hồng", "trắng", "đen", "vàng", "xanh", "kem", "tím", "xám"]:
        if c in lower:
            constraints["color"] = c
            break

    # 4. Trích xuất danh mục
    if any(k in lower for k in ["dạ hội", "evening", "cúp ngực"]):
        constraints["category"] = "evening_dress"
    elif any(k in lower for k in ["chân váy", "váy ngắn", "skirt"]):
        constraints["category"] = "skirt"
    elif any(k in lower for k in ["quần", "pants"]):
        constraints["category"] = "pants"
    elif any(k in lower for k in ["áo", "top", "corset"]):
        constraints["category"] = "top"
    elif any(k in lower for k in ["đầm", "váy", "dress"]):
        constraints["category"] = "dress"

    return constraints
