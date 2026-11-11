"""Official public contact data and UI actions owned by the Support Agent."""

SUPPORT_PHONE = "0798969040"
SUPPORT_PHONE_DISPLAY = "0798 969 040"
SUPPORT_ZALO_URL = "https://zalo.me/3199663178050331455"


def build_call_support_action() -> dict[str, str]:
    return {
        "type": "call_support",
        "label": "Gọi hotline Rentzy",
        "phone": SUPPORT_PHONE,
        "display_phone": SUPPORT_PHONE_DISPLAY,
    }


def build_open_zalo_action() -> dict[str, str]:
    return {
        "type": "open_zalo",
        "label": "Chat Zalo",
        "url": SUPPORT_ZALO_URL,
    }
