"""TechNova Connect: member discovery, friendships, private chat and groups."""
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError
import re
from ..core import db, get_current_user, oid, utcnow, audit, limiter
from ..security import decode_access_token

router = APIRouter()
ACTIVE = {"status": "Active"}

class FriendRequestIn(BaseModel):
    recipient_id: str = Field(min_length=24, max_length=24)

class GroupCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=500)
    member_ids: list[str] = Field(default_factory=list, max_length=100)
    is_private: bool = True

class GroupMemberIn(BaseModel):
    member_id: str = Field(min_length=24, max_length=24)

class MessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)

class ConversationIn(BaseModel):
    member_id: str = Field(min_length=24, max_length=24)

def public_member(doc: dict) -> dict:
    return {"id": str(doc["_id"]), "member_id": doc.get("member_id", ""),
            "name": doc.get("name", "TechNova member"), "role": doc.get("role", "Member"),
            "team": doc.get("team", "Unassigned"), "status": doc.get("status", "Active")}

def public_message(doc: dict) -> dict:
    return {"id": str(doc["_id"]), "conversation_id": str(doc["conversation_id"]),
            "sender_id": doc["sender_id"], "sender_name": doc.get("sender_name", "Member"),
            "message": doc["message"], "created_at": doc["created_at"],
            "edited_at": doc.get("edited_at"), "read_by": doc.get("read_by", [])}

def conversation_access(doc: dict, uid: str):
    if not doc or uid not in doc.get("participants", []):
        raise HTTPException(404, "Conversation not found")
    return doc

class ConnectSocketManager:
    """In-process socket fanout; use shared pub/sub when scaling to multiple workers."""
    def __init__(self):
        self.connections = {}

    async def connect(self, uid: str, websocket: WebSocket):
        await websocket.accept()
        self.connections.setdefault(uid, set()).add(websocket)

    def disconnect(self, uid: str, websocket: WebSocket):
        self.connections.get(uid, set()).discard(websocket)
        if not self.connections.get(uid):
            self.connections.pop(uid, None)

    async def send_user(self, uid: str, event: dict):
        for socket in list(self.connections.get(uid, set())):
            try:
                await socket.send_json(event)
            except Exception:
                self.disconnect(uid, socket)

sockets = ConnectSocketManager()

@router.get("/api/connect/members")
async def connect_members(q: str = "", user: dict = Depends(get_current_user)):
    """Search active members only; never expose email, password or verification fields."""
    query = {"status": {"$in": ["Active", "Pending"]}, "_id": {"$ne": user["_id"]},
             "connect_visibility": {"$ne": "hidden"}}
    term = q.strip()[:80]
    if term:
        query["$or"] = [{"name": {"$regex": re.escape(term), "$options": "i"}},
                        {"member_id": {"$regex": term, "$options": "i"}},
                        {"team": {"$regex": term, "$options": "i"}}]
    docs = await db.users.find(query).sort("name", 1).limit(50).to_list(50)
    return [public_member(doc) for doc in docs]

@router.get("/api/connect/friends")
async def connect_friends(user: dict = Depends(get_current_user)):
    uid = str(user["_id"])
    rows = await db.friendships.find({"user_ids": uid}).to_list(500)
    ids = [oid(x) for row in rows for x in row.get("user_ids", []) if x != uid]
    docs = await db.users.find({"_id": {"$in": ids}, "status": "Active"}).to_list(500) if ids else []
    return [public_member(doc) for doc in docs]

@router.get("/api/connect/requests")
async def connect_requests(user: dict = Depends(get_current_user)):
    uid = str(user["_id"])
    incoming = await db.friend_requests.find({"recipient_id": uid, "status": "pending"}).sort("created_at", -1).to_list(100)
    outgoing = await db.friend_requests.find({"sender_id": uid, "status": "pending"}).sort("created_at", -1).to_list(100)
    ids = {x["sender_id"] for x in incoming} | {x["recipient_id"] for x in outgoing}
    docs = await db.users.find({"_id": {"$in": [oid(x) for x in ids]}}).to_list(200) if ids else []
    people = {str(x["_id"]): public_member(x) for x in docs}
    return {"incoming": [{ "id": str(x["_id"]), "member": people.get(x["sender_id"]) } for x in incoming],
            "outgoing": [{ "id": str(x["_id"]), "member": people.get(x["recipient_id"]) } for x in outgoing]}

@router.post("/api/connect/friends/request", status_code=201)
@limiter.limit("20/minute")
async def send_friend_request(data: FriendRequestIn, request: Request, user: dict = Depends(get_current_user)):
    sender, recipient = str(user["_id"]), data.recipient_id
    if sender == recipient:
        raise HTTPException(400, "You cannot add yourself")
    target = await db.users.find_one({"_id": oid(recipient), **ACTIVE})
    if not target:
        raise HTTPException(404, "Active member not found")
    blocked = await db.user_blocks.find_one({"$or": [{"blocker_id": sender, "blocked_id": recipient},
                                                       {"blocker_id": recipient, "blocked_id": sender}]})
    if blocked:
        raise HTTPException(403, "This connection is unavailable")
    pair = sorted([sender, recipient])
    if await db.friendships.find_one({"user_ids": pair}):
        raise HTTPException(409, "You are already friends")
    existing = await db.friend_requests.find_one({"sender_id": sender, "recipient_id": recipient, "status": "pending"})
    if existing:
        raise HTTPException(409, "Friend request already sent")
    reverse = await db.friend_requests.find_one({"sender_id": recipient, "recipient_id": sender, "status": "pending"})
    if reverse:
        await db.friend_requests.update_one({"_id": reverse["_id"]}, {"$set": {"status": "accepted", "responded_at": utcnow()}})
        await db.friendships.update_one({"pair_key": "|".join(pair)}, {"$setOnInsert": {"user_ids": pair, "pair_key": "|".join(pair), "created_at": utcnow()}}, upsert=True)
        return {"ok": True, "accepted_existing_request": True}
    await db.friend_requests.insert_one({"sender_id": sender, "recipient_id": recipient, "status": "pending", "created_at": utcnow()})
    await db.notifications.insert_one({"user_id": target["_id"], "type": "friend_request", "title": "New friend request", "message": user.get("name", "A member") + " sent you a TechNova friend request.", "read_at": None, "created_at": utcnow()})
    await audit(user, "connect_friend_request_sent", recipient, {}, request)
    return {"ok": True}

@router.post("/api/connect/friends/requests/{request_id}/respond")
async def respond_friend_request(request_id: str, action: str, request: Request, user: dict = Depends(get_current_user)):
    if action not in {"accept", "reject"}:
        raise HTTPException(422, "Action must be accept or reject")
    row = await db.friend_requests.find_one({"_id": oid(request_id), "recipient_id": str(user["_id"]), "status": "pending"})
    if not row:
        raise HTTPException(404, "Pending friend request not found")
    status = "accepted" if action == "accept" else "rejected"
    await db.friend_requests.update_one({"_id": row["_id"], "status": "pending"}, {"$set": {"status": status, "responded_at": utcnow()}})
    if action == "accept":
        pair = sorted([row["sender_id"], row["recipient_id"]])
        await db.friendships.update_one({"pair_key": "|".join(pair)}, {"$setOnInsert": {"user_ids": pair, "pair_key": "|".join(pair), "created_at": utcnow()}}, upsert=True)
    await audit(user, f"connect_friend_request_{status}", request_id, {}, request)
    return {"ok": True, "status": status}

@router.delete("/api/connect/friends/{member_id}")
async def remove_friend(member_id: str, request: Request, user: dict = Depends(get_current_user)):
    uid, other = str(user["_id"]), str(oid(member_id))
    await db.friendships.delete_one({"pair_key": "|".join(sorted([uid, other]))})
    await audit(user, "connect_friend_removed", other, {}, request)
    return {"ok": True}

@router.post("/api/connect/users/{member_id}/block")
async def block_member(member_id: str, request: Request, user: dict = Depends(get_current_user)):
    uid, other = str(user["_id"]), str(oid(member_id))
    if uid == other:
        raise HTTPException(400, "You cannot block yourself")
    await db.user_blocks.update_one({"blocker_id": uid, "blocked_id": other},
        {"$setOnInsert": {"blocker_id": uid, "blocked_id": other, "created_at": utcnow()}}, upsert=True)
    await db.friendships.delete_one({"pair_key": "|".join(sorted([uid, other]))})
    await audit(user, "connect_member_blocked", other, {}, request)
    return {"ok": True}

@router.get("/api/connect/groups")
async def list_groups(user: dict = Depends(get_current_user)):
    uid = str(user["_id"])
    docs = await db.connect_groups.find({"member_ids": uid}).sort("updated_at", -1).to_list(200)
    return [{"id": str(x["_id"]), "name": x["name"], "description": x.get("description", ""),
             "member_ids": x.get("member_ids", []), "created_by": x["created_by"],
             "is_private": x.get("is_private", True)} for x in docs]

@router.post("/api/connect/groups", status_code=201)
async def create_group(data: GroupCreateIn, request: Request, user: dict = Depends(get_current_user)):
    uid = str(user["_id"])
    ids = list(dict.fromkeys([uid] + [str(oid(x)) for x in data.member_ids]))
    docs = await db.users.find({"_id": {"$in": [oid(x) for x in ids]}, "status": "Active"}).to_list(101)
    valid_ids = {str(x["_id"]) for x in docs}
    if valid_ids != set(ids):
        raise HTTPException(400, "One or more selected members are unavailable")
    doc = {"name": data.name.strip(), "description": data.description.strip(), "created_by": uid,
           "member_ids": ids, "admin_ids": [uid], "is_private": data.is_private,
           "created_at": utcnow(), "updated_at": utcnow()}
    result = await db.connect_groups.insert_one(doc)
    conversation = {"type": "group", "group_id": str(result.inserted_id), "title": doc["name"],
                   "participants": ids, "created_by": uid, "created_at": utcnow(), "updated_at": utcnow()}
    conv = await db.conversations.insert_one(conversation)
    await db.connect_groups.update_one({"_id": result.inserted_id}, {"$set": {"conversation_id": str(conv.inserted_id)}})
    for target in docs:
        if str(target["_id"]) != uid:
            await db.notifications.insert_one({"user_id": target["_id"], "type": "group_invite", "title": "Added to a TechNova group", "message": user.get("name", "A member") + " added you to " + doc["name"] + ".", "read_at": None, "created_at": utcnow()})
    await audit(user, "connect_group_created", str(result.inserted_id), {"member_count": len(ids)}, request)
    return {"id": str(result.inserted_id), "name": doc["name"], "conversation_id": str(conv.inserted_id)}

@router.post("/api/connect/groups/{group_id}/members")
async def add_group_member(group_id: str, data: GroupMemberIn, request: Request, user: dict = Depends(get_current_user)):
    group = await db.connect_groups.find_one({"_id": oid(group_id)})
    uid = str(user["_id"])
    if not group or uid not in group.get("member_ids", []):
        raise HTTPException(404, "Group not found")
    if uid not in group.get("admin_ids", []):
        raise HTTPException(403, "Only group admins can invite members")
    target_id = str(oid(data.member_id))
    target = await db.users.find_one({"_id": oid(target_id), **ACTIVE})
    if not target:
        raise HTTPException(404, "Active member not found")
    if await db.user_blocks.find_one({"$or": [{"blocker_id": uid, "blocked_id": target_id}, {"blocker_id": target_id, "blocked_id": uid}]}):
        raise HTTPException(403, "This member cannot be added")
    await db.connect_groups.update_one({"_id": group["_id"]}, {"$addToSet": {"member_ids": target_id}, "$set": {"updated_at": utcnow()}})
    await db.conversations.update_one({"_id": oid(group["conversation_id"])}, {"$addToSet": {"participants": target_id}})
    await db.notifications.insert_one({"user_id": target["_id"], "type": "group_invite", "title": "Group invitation", "message": "You were added to " + group["name"] + ".", "read_at": None, "created_at": utcnow()})
    await audit(user, "connect_group_member_added", group_id, {"member_id": target_id}, request)
    return {"ok": True}

@router.get("/api/connect/conversations")
async def list_conversations(user: dict = Depends(get_current_user)):
    uid = str(user["_id"])
    docs = await db.conversations.find({"participants": uid}).sort("updated_at", -1).limit(100).to_list(100)
    output = []
    for doc in docs:
        last = await db.messages.find_one({"conversation_id": doc["_id"]}, sort=[("created_at", -1)])
        title = doc.get("title", "Conversation")
        other = None
        if doc.get("type") == "direct":
            other_id = next((x for x in doc["participants"] if x != uid), None)
            if other_id:
                member = await db.users.find_one({"_id": oid(other_id), "status": "Active"})
                other = public_member(member) if member else None
                title = other["name"] if other else "Unavailable member"
        output.append({"id": str(doc["_id"]), "type": doc.get("type", "direct"), "title": title,
                       "other_member": other, "group_id": doc.get("group_id"),
                       "last_message": last.get("message", "") if last else "",
                       "updated_at": doc.get("updated_at", doc.get("created_at"))})
    return output

@router.post("/api/connect/conversations", status_code=201)
async def start_conversation(data: ConversationIn, request: Request, user: dict = Depends(get_current_user)):
    uid, other = str(user["_id"]), str(oid(data.member_id))
    if uid == other:
        raise HTTPException(400, "You cannot message yourself")
    target = await db.users.find_one({"_id": oid(other), **ACTIVE})
    if not target:
        raise HTTPException(404, "Active member not found")
    if await db.user_blocks.find_one({"$or": [{"blocker_id": uid, "blocked_id": other}, {"blocker_id": other, "blocked_id": uid}]}):
        raise HTTPException(403, "This conversation is unavailable")
    participants = sorted([uid, other])
    pair_key = "|".join(participants)
    existing = await db.conversations.find_one({"type": "direct", "participant_pair": pair_key})
    if existing:
        return {"id": str(existing["_id"])}
    doc = {"type": "direct", "participants": participants, "participant_pair": pair_key, "created_by": uid, "created_at": utcnow(), "updated_at": utcnow()}
    try:
        result = await db.conversations.insert_one(doc)
    except DuplicateKeyError:
        existing = await db.conversations.find_one({"type": "direct", "participant_pair": pair_key})
        if not existing:
            raise HTTPException(409, "Could not start conversation; retry")
        return {"id": str(existing["_id"])}
    await audit(user, "connect_conversation_started", str(result.inserted_id), {}, request)
    return {"id": str(result.inserted_id)}

@router.get("/api/connect/conversations/{conversation_id}/messages")
async def get_messages(conversation_id: str, before: str = "", limit: int = 50, user: dict = Depends(get_current_user)):
    uid = str(user["_id"])
    conv = await db.conversations.find_one({"_id": oid(conversation_id)})
    conversation_access(conv, uid)
    limit = max(1, min(limit, 100))
    query = {"conversation_id": conv["_id"]}
    if before:
        try:
            query["created_at"] = {"$lt": __import__("datetime").datetime.fromisoformat(before)}
        except ValueError:
            raise HTTPException(422, "Invalid pagination timestamp")
    docs = await db.messages.find(query).sort("created_at", -1).limit(limit).to_list(limit)
    await db.messages.update_many({"conversation_id": conv["_id"], "sender_id": {"$ne": uid}, "read_by": {"$ne": uid}},
                                  {"$addToSet": {"read_by": uid}})
    return [public_message(x) for x in reversed(docs)]

@router.post("/api/connect/conversations/{conversation_id}/messages", status_code=201)
@limiter.limit("40/minute")
async def send_message(conversation_id: str, data: MessageIn, request: Request, user: dict = Depends(get_current_user)):
    uid = str(user["_id"])
    conv = await db.conversations.find_one({"_id": oid(conversation_id)})
    conversation_access(conv, uid)
    if conv.get("type") == "direct":
        other = next((x for x in conv.get("participants", []) if x != uid), None)
        if not other or await db.user_blocks.find_one({"$or": [{"blocker_id": uid, "blocked_id": other}, {"blocker_id": other, "blocked_id": uid}]}):
            raise HTTPException(403, "Messaging is unavailable for this conversation")
    body = data.message.strip()
    if not body:
        raise HTTPException(422, "Message cannot be empty")
    now = utcnow()
    doc = {"conversation_id": conv["_id"], "sender_id": uid, "sender_name": user.get("name", "Member"),
           "message": body, "created_at": now, "read_by": [uid]}
    result = await db.messages.insert_one(doc)
    await db.conversations.update_one({"_id": conv["_id"]}, {"$set": {"updated_at": now}})
    event = {"type": "message:new", "message": public_message({"_id": result.inserted_id, **doc})}
    for recipient_id in conv.get("participants", []):
        if recipient_id != uid:
            await sockets.send_user(recipient_id, event)
            recipient = await db.users.find_one({"_id": oid(recipient_id), "status": "Active"})
            if recipient:
                await db.notifications.insert_one({"user_id": recipient["_id"], "type": "chat_message", "title": "New TechNova message", "message": user.get("name", "A member") + " sent you a message.", "read_at": None, "created_at": now})
    return public_message({"_id": result.inserted_id, **doc})

@router.websocket("/api/connect/ws")
async def connect_websocket(websocket: WebSocket, token: str = ""):
    try:
        payload = decode_access_token(token)
        uid = payload.get("sub")
        user = await db.users.find_one({"_id": oid(uid), "status": "Active"})
        if not user or (user.get("role") in {"Founder", "Core Management"} and
                        (not user.get("two_factor_enabled") or payload.get("mfa_verified") is not True)):
            await websocket.close(code=4401)
            return
    except Exception:
        await websocket.close(code=4401)
        return
    await sockets.connect(str(user["_id"]), websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        sockets.disconnect(str(user["_id"]), websocket)
