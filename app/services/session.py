import json
import logging
import re
from copy import deepcopy
from typing import Optional, Dict, Any, List, Sequence
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from datetime import datetime
from app.core.config import settings
from app.schemas.chat import SessionState, ChatMessage
from app.core.actions import PendingAction
from app.core.session_errors import SessionError, SessionStoreUnavailable

logger = logging.getLogger(__name__)

class SessionService:
    def __init__(self):
        self._redis_client: Optional[Redis] = None
        self._memory_store: Dict[str, Dict[str, Any]] = {}
        self._init_redis()

    def _init_redis(self):
        client = None
        try:
            client = Redis(
                host=settings.REDIS_HOST,
                port=settings.REDIS_PORT,
                password=settings.REDIS_PASSWORD or None,
                db=settings.REDIS_DB,
                decode_responses=True,
                socket_connect_timeout=3,
                socket_timeout=3,
                retry=Retry(NoBackoff(), 0),
            )
            client.ping()
            self._redis_client = client
            logger.info("Kết nối Redis Session Store thành công!")
        except Exception as e:
            logger.warning("[SessionStore:ConnectFailed] type=%s", type(e).__name__)
            # Keep the client in production so redis-py can reconnect on the
            # next request. A process-local session is not shared across workers.
            self._redis_client = client if settings.is_production else None

    def _get_redis_key(self, session_id: str) -> str:
        """Tạo Key cấu trúc chuẩn hóa namespace cho Redis Insight (Folder: rentzy -> session -> session_id)."""
        return f"rentzy:session:{session_id}"

    def _get_phone_index_key(self, phone: str) -> str:
        clean_phone = re.sub(r"[\s.\-_()]", "", str(phone).strip())
        return f"rentzy:phone_index:{clean_phone}"

    def get_session(self, session_id: str) -> SessionState:
        """Lấy thông tin SessionState từ Redis Hash (hoặc Memory Fallback)."""
        key = self._get_redis_key(session_id)

        if self._redis_client:
            try:
                # 1. Đọc dữ liệu dạng Redis Hash
                hash_data = self._redis_client.hgetall(key)
                if hash_data:
                    messages_raw = json.loads(hash_data.get("messages", "[]"))
                    messages = [ChatMessage(**m) for m in messages_raw]
                    focused_raw = hash_data.get("focused_product")
                    focused_product = json.loads(focused_raw) if focused_raw else None
                    contexts_raw = hash_data.get("product_contexts")
                    product_contexts = json.loads(contexts_raw) if contexts_raw else []
                    searches_raw = hash_data.get("visual_searches")
                    visual_searches = json.loads(searches_raw) if searches_raw else []
                    pending_visual_raw = hash_data.get("pending_visual_selection")
                    asked_raw = hash_data.get("asked_products")
                    asked_products = json.loads(asked_raw) if asked_raw else []
                    request_events_raw = hash_data.get("product_request_events")
                    product_request_events = json.loads(request_events_raw) if request_events_raw else []
                    shown_assets_raw = hash_data.get("shown_knowledge_assets")
                    shown_knowledge_assets = json.loads(shown_assets_raw) if shown_assets_raw else []
                    last_fact_raw = hash_data.get("last_product_fact_request")
                    profile_raw = hash_data.get("user_profile")
                    user_profile = json.loads(profile_raw) if profile_raw else None
                    capture_raw = hash_data.get("contact_capture")
                    contact_capture = json.loads(capture_raw) if capture_raw else {}
                    is_guest = hash_data.get("is_guest", "0") in ("1", "true", "True")
                    has_contact = hash_data.get("has_contact_info", "0") in ("1", "true", "True")
                    contact_invited = hash_data.get("contact_invited", "0") in ("1", "true", "True")
                    profile_update_raw = hash_data.get("profile_update")
                    pending_action_raw = hash_data.get("pending_action")
                    consultation_offer_raw = hash_data.get("pending_consultation_offer")

                    restored = SessionState(
                        session_id=session_id,
                        messages=messages,
                        fallback_count=int(hash_data.get("fallback_count", 0)),
                        current_intent=hash_data.get("current_intent") or None,
                        focused_product=focused_product,
                        product_contexts=product_contexts,
                        visual_searches=visual_searches,
                        pending_visual_selection=json.loads(pending_visual_raw) if pending_visual_raw else [],
                        asked_products=asked_products,
                        product_request_events=product_request_events,
                        shown_knowledge_assets=shown_knowledge_assets,
                        last_product_fact_request=json.loads(last_fact_raw) if last_fact_raw else None,
                        user_profile=user_profile,
                        contact_capture=contact_capture,
                        is_guest=is_guest,
                        has_contact_info=has_contact,
                        contact_invited=contact_invited,
                        pending_consultation_offer=json.loads(consultation_offer_raw) if consultation_offer_raw else None,
                        consultation_requested=hash_data.get("consultation_requested", "0") in ("1", "true", "True"),
                        profile_update=json.loads(profile_update_raw) if profile_update_raw else {},
                        pending_action=(
                            PendingAction(**json.loads(pending_action_raw))
                            if pending_action_raw else None
                        ),
                        profile_revision=int(hash_data.get("profile_revision", 0)),
                        created_at=hash_data.get("created_at", datetime.now().isoformat()),
                        updated_at=hash_data.get("updated_at", datetime.now().isoformat())
                    )
                    return restored

                # 2. Fallback đọc key cũ (session:{session_id}) nếu có dữ liệu legacy
                legacy_key = f"session:{session_id}"
                legacy_str = self._redis_client.get(legacy_key)
                if legacy_str:
                    data_dict = json.loads(legacy_str)
                    session = SessionState(**data_dict)
                    self.save_session(session)
                    self._redis_client.delete(legacy_key)
                    return session

            except SessionError:
                raise
            except Exception as e:
                logger.warning("[SessionStore:ReadFailed] type=%s", type(e).__name__)
                raise SessionStoreUnavailable() from e

        if settings.is_production and self._redis_client is None:
            raise SessionStoreUnavailable("Redis session store unavailable")

        # Memory store fallback
        mem_data = self._memory_store.get(key)
        if mem_data:
            restored = SessionState(**deepcopy(mem_data))
            return restored

        # Chưa có session -> Tạo mới
        return SessionState(session_id=session_id)

    def save_session(self, session: SessionState, ttl_seconds: Optional[int] = None,
                     *, previous_phone: Optional[str] = None) -> bool:
        """Save the current snapshot without locks or version checks."""
        key = self._get_redis_key(session.session_id)
        session.updated_at = datetime.now().isoformat()
        ttl = ttl_seconds if ttl_seconds is not None else settings.REDIS_TTL
        phone = str((session.user_profile or {}).get("phone") or "")
        if self._redis_client:
            try:
                old_index = self._get_phone_index_key(previous_phone) if previous_phone else None
                remove_old = bool(old_index and previous_phone != phone and
                                  self._redis_client.get(old_index) == session.session_id)
                # Batch writes without WATCH, MULTI, leases or compare-and-set.
                with self._redis_client.pipeline(transaction=False) as pipe:
                    pipe.hset(key, mapping=self._serialize_session(session))
                    pipe.expire(key, ttl)
                    if remove_old:
                        pipe.delete(old_index)
                    if previous_phone is not None and phone:
                        pipe.setex(self._get_phone_index_key(phone), ttl, session.session_id)
                    pipe.execute()
            except Exception as exc:
                raise SessionStoreUnavailable() from exc
        else:
            if settings.is_production:
                raise SessionStoreUnavailable()
            self._memory_store[key] = deepcopy(session.model_dump())
        return True

    @staticmethod
    def _serialize_session(session: SessionState) -> Dict[str, str]:
        """Build the canonical Redis hash payload for session writes."""
        messages = [message.model_dump() for message in session.messages]
        return {
            "session_id": session.session_id,
            "fallback_count": str(session.fallback_count),
            "current_intent": session.current_intent or "",
            "focused_product": "",  # legacy key; runtime selection comes from product contexts/events
            "product_contexts": json.dumps(session.product_contexts, ensure_ascii=False),
            "visual_searches": json.dumps(session.visual_searches, ensure_ascii=False),
            "pending_visual_selection": json.dumps(session.pending_visual_selection),
            "asked_products": json.dumps(session.asked_products, ensure_ascii=False),
            "product_request_events": json.dumps(session.product_request_events, ensure_ascii=False),
            "shown_knowledge_assets": json.dumps(session.shown_knowledge_assets, ensure_ascii=False),
            "last_product_fact_request": json.dumps(session.last_product_fact_request, ensure_ascii=False) if session.last_product_fact_request else "",
            "user_profile": json.dumps(session.user_profile, ensure_ascii=False) if session.user_profile else "",
            "contact_capture": json.dumps(session.contact_capture, ensure_ascii=False),
            "profile_update": json.dumps(session.profile_update, ensure_ascii=False),
            "pending_action": (
                json.dumps(session.pending_action.model_dump(), ensure_ascii=False)
                if session.pending_action else ""
            ),
            "profile_revision": str(session.profile_revision),
            "is_guest": "1" if session.is_guest else "0",
            "has_contact_info": "1" if session.has_contact_info else "0",
            "contact_invited": "1" if session.contact_invited else "0",
            "pending_consultation_offer": json.dumps(session.pending_consultation_offer, ensure_ascii=False) if session.pending_consultation_offer else "",
            "consultation_requested": "1" if session.consultation_requested else "0",
            "created_at": str(session.created_at),
            "updated_at": str(session.updated_at),
            "messages": json.dumps(messages, ensure_ascii=False, indent=2),
        }

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        intent: Optional[str] = None,
        image_url: Optional[str] = None,
        segments: Optional[List[str]] = None,
    ) -> SessionState:
        """Thêm tin nhắn mới vào Chat History của phiên và cập nhật current_intent nếu có."""
        session = self.get_session(session_id)
        clean_segments = [s for s in (segments or []) if isinstance(s, str) and s.strip()] or None
        session.messages.append(
            ChatMessage(role=role, content=content, image_url=image_url, segments=clean_segments)
        )
        if intent:
            session.current_intent = intent
        self.save_session(session)
        return session

    def set_focused_product(self, session_id: str, product: Optional[Dict[str, Any]]) -> SessionState:
        """Legacy compatibility method. Product selection is resolved per request."""
        return self.get_session(session_id)

    def record_visual_search(
        self, session_id: str, result_type: Optional[str], products: List[Dict[str, Any]],
        recommendations: List[Dict[str, Any]],
    ) -> SessionState:
        session = self.get_session(session_id)
        session.pending_visual_selection = []
        session.last_product_fact_request = None
        session.visual_searches.append({
            "result_type": result_type,
            "created_at": datetime.now().isoformat(),
            "products": [dict(item) for item in products],
            "recommendations": [dict(item) for item in recommendations],
        })
        self.save_session(session)
        return session

    def set_pending_visual_selection(self, session_id: str, product_ids: List[str]) -> None:
        session = self.get_session(session_id)
        session.pending_visual_selection = list(dict.fromkeys(str(item) for item in product_ids if item))
        self.save_session(session)

    def mark_contact_invited(self, session_id: str) -> bool:
        session = self.get_session(session_id)
        if session.has_contact_info:
            return False
        # Keep this flag for typed-phone replies and history restoration. It
        # records whether contact was ever invited, not whether a later offer
        # should be suppressed after the customer chose "later".
        if not session.contact_invited:
            session.contact_invited = True
            self.save_session(session)
        return True

    def set_consultation_offer(self, session_id: str, offer: Optional[Dict[str, Any]]) -> SessionState:
        session = self.get_session(session_id)
        session.pending_consultation_offer = dict(offer) if offer else None
        self.save_session(session)
        return session

    def mark_consultation_requested(self, session_id: str) -> SessionState:
        session = self.get_session(session_id)
        session.consultation_requested = True
        session.pending_consultation_offer = None
        self.save_session(session)
        return session

    def record_shown_knowledge_assets(
        self,
        session_id: str,
        sources: List[Dict[str, Any]],
        *,
        topics: Sequence[str] = (),
    ) -> SessionState:
        """Persist knowledge asset URLs already delivered to the user in this session."""
        if not sources:
            return self.get_session(session_id)
        session = self.get_session(session_id)
        existing_urls = {
            str(entry.get("asset_url") or "").strip(): entry
            for entry in (session.shown_knowledge_assets or [])
            if isinstance(entry, dict) and str(entry.get("asset_url") or "").strip()
        }
        primary_topic = next((str(t).strip() for t in topics if str(t or "").strip()), "")
        changed = False
        for src in sources:
            if not isinstance(src, dict):
                continue
            doc_id = str(src.get("document_id") or "").strip()
            doc_title = str(src.get("document_title") or "Tài liệu Rentzy").strip()
            src_topic = str(src.get("topic") or primary_topic or "").strip()
            for raw_url in src.get("asset_urls") or []:
                url = str(raw_url or "").strip()
                if not url:
                    continue
                if url in existing_urls:
                    entry = existing_urls[url]
                    if src_topic and not entry.get("topic"):
                        entry["topic"] = src_topic
                        changed = True
                    continue
                record = {
                    "asset_url": url,
                    "document_id": doc_id,
                    "document_title": doc_title,
                    "topic": src_topic,
                }
                session.shown_knowledge_assets.append(record)
                existing_urls[url] = record
                changed = True
        if changed:
            self.save_session(session)
        return session

    def record_asked_products(
        self, session_id: str, products: List[Dict[str, Any]], *,
        action_name: Optional[str] = None, sub_intent: Optional[str] = None,
        task_index: int = 0,
    ) -> None:
        if not products:
            return
        session = self.get_session(session_id)
        # Bind this question to catalog products already displayed in this session.
        # Do not trust IDs or names proposed by the classifier/LLM alone.
        known_products = {
            str(item.get("product_id")): item
            for context in session.product_contexts
            for item in (context.get("products") or [])
            if item.get("product_id")
        }
        for search in session.visual_searches:
            for item in (search.get("products") or []) + (search.get("recommendations") or []):
                if item.get("product_id"):
                    known_products[str(item["product_id"])] = item
        resolved = []
        for item in products:
            product_id = str(item.get("product_id") or "")
            if product_id in known_products and not any(p["product_id"] == product_id for p in resolved):
                known = known_products[product_id]
                resolved.append({"product_id": product_id, "name": known.get("name") or product_id})
        for item in resolved:
            if not any(str(existing.get("product_id")) == item["product_id"] for existing in session.asked_products):
                session.asked_products.append(item)
        user_turn = sum(message.role == "user" for message in session.messages)
        if resolved and user_turn and session.messages[-1].role == "user":
            event = {
                "user_turn": user_turn,
                "products": resolved,
                "action_name": action_name,
                "sub_intent": sub_intent,
                "task_index": task_index,
                "context_count": len(session.product_contexts),
            }
            session.product_request_events = [
                previous for previous in session.product_request_events
                if not (previous.get("user_turn") == user_turn
                        and previous.get("task_index", 0) == task_index)
            ] + [event]
        self.save_session(session)

    def get_focused_product(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Lấy thông tin sản phẩm đang được thảo luận gần nhất trong phiên."""
        session = self.get_session(session_id)
        return session.focused_product

    def set_last_product_fact_request(self, session_id: str, sub_intent: str) -> None:
        session = self.get_session(session_id)
        session.last_product_fact_request = {"sub_intent": sub_intent}
        self.save_session(session)

    def add_product_context(
        self,
        session_id: str,
        products: List[Dict[str, Any]],
        *,
        source: str,
    ) -> SessionState:
        """Append a displayed group without treating its first item as selected."""
        from app.services.product_context import build_product_context

        session = self.get_session(session_id)
        if products:
            session.product_contexts.append(
                build_product_context(
                    products,
                    source=source,
                    created_at=datetime.now().isoformat(),
                    turn_index=len(session.product_contexts) + 1,
                    user_turn=sum(message.role == "user" for message in session.messages),
                )
            )
            session.last_product_fact_request = None
            self.save_session(session)
        return session

    def reset_fallback_count(self, session_id: str) -> SessionState:
        """Đặt lại biến đếm số lần thất bại (Fallback count = 0)."""
        session = self.get_session(session_id)
        session.fallback_count = 0
        self.save_session(session)
        return session

    def increment_fallback_count(self, session_id: str) -> int:
        """Tăng số lần liên tiếp không hiểu nhu cầu lên 1 và trả về số đếm mới."""
        session = self.get_session(session_id)
        session.fallback_count += 1
        self.save_session(session)
        return session.fallback_count

    def set_user_profile(self, session_id: str, profile: Optional[Dict[str, Any]], is_guest: bool = False) -> SessionState:
        """Cập nhật thông tin khách hàng, đánh dấu trạng thái có SĐT hoặc khách vãng lai."""
        session = self.get_session(session_id)
        previous_phone = str((session.user_profile or {}).get("phone") or "")
        session.user_profile = profile
        session.is_guest = is_guest
        has_contact = bool(profile and profile.get("phone"))
        session.has_contact_info = has_contact
        self.save_session(session, previous_phone=previous_phone)
        return session

    def set_profile_update(self, session_id: str, state: Optional[Dict[str, Any]]) -> SessionState:
        """Persist a backend-owned customer profile update state machine."""
        session = self.get_session(session_id)
        session.profile_update = dict(state or {})
        self.save_session(session)
        return session

    def set_pending_action(
        self,
        session_id: str,
        pending_action: Optional[PendingAction],
    ) -> SessionState:
        """Persist the backend-owned action lifecycle in the current session."""
        session = self.get_session(session_id)
        session.pending_action = pending_action
        self.save_session(session)
        return session

    def update_verified_phone(self, session_id: str, new_phone: str) -> SessionState:
        """Replace a verified phone while preserving the stable conversation session."""
        session = self.get_session(session_id)
        if not session.has_contact_info or not session.user_profile:
            raise ValueError("Session chưa có thông tin khách hàng đã xác minh.")

        existing = self.get_session_by_phone(new_phone)
        if existing and existing.session_id != session_id and existing.has_contact_info:
            raise ValueError("Số điện thoại này đang được liên kết với một phiên khác.")

        old_phone = str(session.user_profile.get("phone") or "")
        updated_profile = dict(session.user_profile)
        updated_profile["phone"] = new_phone
        session.user_profile = updated_profile
        session.profile_revision += 1
        session.profile_update = {}
        session.updated_at = datetime.now().isoformat()

        self.save_session(session, previous_phone=old_phone)

        logger.info(
            "[Identity:PhoneIndexUpdated] Session=%s Revision=%s",
            session_id,
            session.profile_revision,
        )
        return session

    def set_contact_capture(
        self,
        session_id: str,
        *,
        profile: Optional[Dict[str, Any]] = None,
        pending: bool,
        pending_request: Optional[str] = None,
    ) -> SessionState:
        """Persist partial contact data without creating an identified session."""
        session = self.get_session(session_id)
        current = dict(session.contact_capture or {})
        current["pending"] = bool(pending)
        if profile is not None:
            current["profile"] = {
                key: value for key, value in profile.items()
                if key in {"name", "phone", "email"} and value
            }
        if pending_request is not None:
            current["pending_request"] = pending_request
        session.contact_capture = current if pending or current.get("profile") else {}
        self.save_session(session)
        return session

    def clear_contact_capture(self, session_id: str) -> SessionState:
        session = self.get_session(session_id)
        session.contact_capture = {}
        self.save_session(session)
        return session

    def get_session_by_phone(self, phone: str) -> Optional[SessionState]:
        """Tìm session_id còn hạn trong 24h dựa vào số điện thoại của khách hàng."""
        if not phone:
            return None
        phone_key = self._get_phone_index_key(phone)
        if self._redis_client:
            try:
                session_id = self._redis_client.get(phone_key)
                if session_id:
                    return self.get_session(session_id)
            except Exception as e:
                raise SessionStoreUnavailable() from e
        candidates = deepcopy(list(self._memory_store.values()))
        for data in candidates:
            try:
                session = SessionState(**data)
                stored_phone = str((session.user_profile or {}).get("phone") or "")
                if stored_phone and self._get_phone_index_key(stored_phone) == self._get_phone_index_key(phone):
                    return session
            except Exception:
                continue
        return None

    def get_chat_history(self, session_id: str) -> List[ChatMessage]:
        """Lấy toàn bộ tin nhắn trong phiên nếu còn trong thời hạn 24h."""
        session = self.get_session(session_id)
        return session.messages

    def migrate_session(
        self,
        old_session_id: str,
        new_session_id: str,
        *,
        replace_destination: bool = False,
    ) -> SessionState:
        """
        Di chuyển toàn bộ tin nhắn và trạng thái từ session cũ sang session mới.
        `replace_destination=True` keeps only the current guest conversation;
        history restoration remains an explicit, separate flow.
        """
        if not old_session_id or not new_session_id or old_session_id == new_session_id:
            return self.get_session(new_session_id or old_session_id)

        old_session = self.get_session(old_session_id)
        new_session = self.get_session(new_session_id)

        if replace_destination:
            new_session = old_session.model_copy(deep=True)
            new_session.session_id = new_session_id
        else:
            destination_turn_shift = 0
            destination_context_count = len(new_session.product_contexts)
            # Nếu session cũ có tin nhắn mà session mới chưa có
            if old_session.messages and not new_session.messages:
                new_session.messages = list(old_session.messages)
            elif old_session.messages and new_session.messages:
                # Nếu cả 2 đều có tin nhắn, ghép nối tin nhắn cũ vào trước nếu chưa tồn tại
                existing_contents = {(m.role, m.content, m.timestamp) for m in new_session.messages}
                prepended = [m for m in old_session.messages if (m.role, m.content, m.timestamp) not in existing_contents]
                destination_turn_shift = sum(message.role == "user" for message in prepended)
                new_session.messages = prepended + new_session.messages

            if old_session.current_intent and not new_session.current_intent:
                new_session.current_intent = old_session.current_intent
            if old_session.contact_capture:
                merged_capture = dict(new_session.contact_capture or {})
                old_capture = dict(old_session.contact_capture)
                old_profile = dict(old_capture.get("profile") or {})
                old_profile.update(merged_capture.get("profile") or {})
                old_capture.update(merged_capture)
                if old_profile:
                    old_capture["profile"] = old_profile
                new_session.contact_capture = old_capture
            if old_session.pending_action and not new_session.pending_action:
                new_session.pending_action = old_session.pending_action.model_copy(deep=True)

            # Product groups are part of the conversation history. Preserve every
            # group when a guest session is upgraded, while avoiding duplicates if
            # the destination session already contains the same group.
            if old_session.product_contexts:
                merged_contexts = [dict(context) for context in old_session.product_contexts]
                for context in new_session.product_contexts:
                    if context not in old_session.product_contexts:
                        shifted = dict(context)
                        if type(shifted.get("user_turn")) is int:
                            shifted["user_turn"] += destination_turn_shift
                        merged_contexts.append(shifted)
                for index, context in enumerate(merged_contexts, 1):
                    context["turn_index"] = index
                new_session.product_contexts = merged_contexts
            elif destination_turn_shift:
                new_session.product_contexts = [
                    {**context, "user_turn": context["user_turn"] + destination_turn_shift}
                    if type(context.get("user_turn")) is int else dict(context)
                    for context in new_session.product_contexts
                ]

            merged_searches = list(old_session.visual_searches)
            merged_searches.extend(item for item in new_session.visual_searches if item not in merged_searches)
            new_session.visual_searches = merged_searches

            merged_events = [dict(event) for event in old_session.product_request_events]
            destination_context_shift = len(new_session.product_contexts) - destination_context_count
            for event in new_session.product_request_events:
                shifted = dict(event)
                if type(shifted.get("user_turn")) is int:
                    shifted["user_turn"] += destination_turn_shift
                if type(shifted.get("context_count")) is int:
                    shifted["context_count"] += destination_context_shift
                if shifted not in merged_events:
                    merged_events.append(shifted)
            new_session.product_request_events = merged_events
            merged_asked = list(old_session.asked_products)
            known_asked = {str(item.get("product_id")) for item in merged_asked}
            for item in new_session.asked_products:
                if str(item.get("product_id")) not in known_asked:
                    merged_asked.append(item)
                    known_asked.add(str(item.get("product_id")))
            new_session.asked_products = merged_asked
            if not new_session.last_product_fact_request:
                new_session.last_product_fact_request = old_session.last_product_fact_request
            if not new_session.pending_visual_selection:
                new_session.pending_visual_selection = list(old_session.pending_visual_selection)

            merged_assets: List[Dict[str, Any]] = []
            seen_asset_urls = set()
            for entry in list(old_session.shown_knowledge_assets or []) + list(new_session.shown_knowledge_assets or []):
                if not isinstance(entry, dict):
                    continue
                url = str(entry.get("asset_url") or "").strip()
                if not url or url in seen_asset_urls:
                    continue
                seen_asset_urls.add(url)
                merged_assets.append(dict(entry))
            new_session.shown_knowledge_assets = merged_assets

        persisted_to_primary = self.save_session(new_session)

        # Xóa session cũ trong Redis & Memory store
        old_key = self._get_redis_key(old_session_id)
        if self._redis_client and persisted_to_primary:
            self.clear_session(old_session_id)
        if not self._redis_client or persisted_to_primary:
            self._memory_store.pop(old_key, None)
        elif not persisted_to_primary:
            logger.warning(
                "[Session:MigrateDeferredCleanup] Session nguồn %s được giữ lại vì Redis chưa lưu được session đích %s",
                old_session_id,
                new_session_id,
            )

        logger.info("[Session:Migrate] Đã di chuyển thành công session từ %s sang %s", old_session_id, new_session_id)
        return new_session

    def clear_session(self, session_id: str) -> None:
        """Delete session data and its phone index without acquiring a lock."""
        key = self._get_redis_key(session_id)
        session = self.get_session(session_id)
        phone = str((session.user_profile or {}).get("phone") or "")
        if self._redis_client:
            try:
                phone_key = self._get_phone_index_key(phone) if phone else None
                remove_phone = bool(phone_key and self._redis_client.get(phone_key) == session_id)
                with self._redis_client.pipeline(transaction=False) as pipe:
                    pipe.delete(key)
                    pipe.delete(f"session:{session_id}")
                    if remove_phone:
                        pipe.delete(phone_key)
                    pipe.execute()
                logger.info("[Session:Clear] Session=%s PhoneIndexRemoved=%s", session_id, remove_phone)
            except Exception as exc:
                raise SessionStoreUnavailable() from exc
        self._memory_store.pop(key, None)

session_service = SessionService()
