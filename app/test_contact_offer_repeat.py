"""Image results stay conversational until the customer requests consultation."""

from io import BytesIO

from fastapi import UploadFile

from app.api.v1 import products as products_api
from app.core.actions import ActionRequest
from app.schemas.chat import SessionState
from app.services.action_workflow import action_workflow_service


def test_visual_search_records_products_without_opening_contact_form(monkeypatch):
    session = SessionState(session_id="chat-repeat-offer")
    saved = []
    monkeypatch.setattr(products_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(products_api, "validate_and_process_image", lambda raw: (raw, "image/png"))
    monkeypatch.setattr(products_api, "enqueue_update", lambda *_: None)
    monkeypatch.setattr(products_api.session_service, "get_session", lambda *_: session)
    monkeypatch.setattr(products_api.session_service, "save_session", lambda value: saved.append(value.contact_invited))

    result_type = "exact_match"
    product = {
        "product_id": "dress-1", "name": "Váy mẫu A", "category": "dress",
        "rental_price": 300000, "similarity_score": 1.0,
    }

    def catalog_result(_):
        return {
            "reply_message": "Đây là mẫu trong ảnh.",
            "visual_result_type": result_type,
            "products": [product] if result_type == "exact_match" else [],
        }

    monkeypatch.setattr(products_api, "run_catalog_agent", catalog_result)

    def search():
        upload = UploadFile(file=BytesIO(b"test-image"), filename="dress.png")
        return products_api.visual_product_search(
            x_rentzy_session_token="token", image=upload, session_id=session.session_id,
            message=None, limit=4,
        )

    assert search().offer_contact is False
    assert session.contact_invited is False
    assert search().offer_contact is False
    assert len(session.visual_searches) == 2
    assert session.visual_searches[0]["products"][0]["similarity_score"] == 1.0
    assert session.product_contexts[0]["products"][0]["match_type"] is None

    result_type = "no_confident_match"
    assert search().offer_contact is False

    session.user_profile = {"phone": "0901234567"}
    session.has_contact_info = True
    result_type = "exact_match"
    monkeypatch.setattr(products_api, "validate_session_token", lambda *_: False)
    assert search().offer_contact is False
    assert saved.count(True) == 0


def test_reference_cards_do_not_invite_until_customer_selects_one(monkeypatch):
    session = SessionState(session_id="chat-reference-offer")
    monkeypatch.setattr(products_api, "require_session_access", lambda *_: None)
    monkeypatch.setattr(products_api, "validate_and_process_image", lambda raw: (raw, "image/png"))
    monkeypatch.setattr(products_api, "enqueue_update", lambda *_: None)
    monkeypatch.setattr(products_api.session_service, "get_session", lambda *_: session)
    monkeypatch.setattr(products_api.session_service, "save_session", lambda *_: None)

    reference = {
        "product_id": "dress-2", "name": "Váy tham khảo", "category": "dress",
        "rental_price": 300000, "similarity_score": 0.82,
    }
    monkeypatch.setattr(products_api, "run_catalog_agent", lambda _: {
        "reply_message": "Chưa xác nhận được đúng mẫu trong ảnh.",
        "visual_result_type": "no_confident_match",
        "products": [], "recommendation_products": [reference],
    })
    with monkeypatch.context() as patch:
        patch.setattr("app.services.llm.llm_service.generate_content", lambda **_: (_ for _ in ()).throw(AssertionError("unexpected image LLM call")))
        result = products_api.visual_product_search(
            x_rentzy_session_token="token",
            image=UploadFile(file=BytesIO(b"test-image"), filename="dress.png"),
            session_id=session.session_id, message=None, limit=4,
        )

    assert result.offer_contact is False
    assert session.contact_invited is False
    assert session.visual_searches[0]["recommendations"][0]["product_id"] == "dress-2"

    action = action_workflow_service.execute(session.session_id, ActionRequest(
        name="offer_visual_contact", source="llm", arguments={
            "message": "Tư vấn mẫu thứ 1", "intent_confirmed": True,
        },
    ))
    assert action.status == "requires_information"
    assert action.response_code == "VISUAL_CONTACT_INFO_REQUIRED"
    assert action.missing_fields == ["phone"]
    assert action.data["product"]["product_id"] == "dress-2"
    assert session.contact_invited is True
