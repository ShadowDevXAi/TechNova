import React, { useCallback, useEffect, useMemo, useState } from "react";
import { api, API_BASE } from "../../api/client.js";
import { Search, Users, UserPlus, MessageCircle, Send, Plus, RefreshCw, Shield, X } from "lucide-react";
import "./Connect.css";

export default function Connect({ token, user }) {
  const [tab, setTab] = useState("messages");
  const [members, setMembers] = useState([]);
  const [friends, setFriends] = useState([]);
  const [requests, setRequests] = useState({ incoming: [], outgoing: [] });
  const [conversations, setConversations] = useState([]);
  const [groups, setGroups] = useState([]);
  const [activeId, setActiveId] = useState("");
  const [messages, setMessages] = useState([]);
  const [query, setQuery] = useState("");
  const [draft, setDraft] = useState("");
  const [groupName, setGroupName] = useState("");
  const [groupDescription, setGroupDescription] = useState("");
  const [selectedMembers, setSelectedMembers] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const loadCore = useCallback(async () => {
    try {
      const [people, friendList, requestList, chats, groupList] = await Promise.all([
        api("/connect/members", token),
        api("/connect/friends", token),
        api("/connect/requests", token),
        api("/connect/conversations", token),
        api("/connect/groups", token),
      ]);
      setMembers(people || []);
      setFriends(friendList || []);
      setRequests(requestList || { incoming: [], outgoing: [] });
      setConversations(chats || []);
      setGroups(groupList || []);
      setError("");
    } catch (e) { setError(e.message || "Could not load TechNova Connect."); }
  }, [token]);

  const loadMessages = useCallback(async (id) => {
    if (!id) { setMessages([]); return; }
    try { setMessages(await api("/connect/conversations/" + id + "/messages?limit=60", token) || []); }
    catch (e) { setError(e.message || "Could not load messages."); }
  }, [token]);

  useEffect(() => { loadCore(); }, [loadCore]);
  useEffect(() => {
    const timer = window.setInterval(loadCore, 12000);
    return () => window.clearInterval(timer);
  }, [loadCore]);
  useEffect(() => { loadMessages(activeId); }, [activeId, loadMessages]);

  // WebSocket events refresh persisted history; REST remains the source of truth.
  useEffect(() => {
    if (!token) return undefined;
    let socket;
    let retry;
    let disposed = false;
    const connect = () => {
      if (disposed) return;
      const wsBase = API_BASE.replace(/^https:/, "wss:").replace(/^http:/, "ws:");
      socket = new WebSocket(wsBase + "/api/connect/ws?token=" + encodeURIComponent(token));
      socket.onmessage = (event) => {
        try {
          const payload = JSON.parse(event.data);
          if (payload.type === "message:new") {
            loadCore();
            if (payload.message?.conversation_id === activeId) loadMessages(activeId);
          }
        } catch { /* Ignore malformed event frames; persisted history remains available. */ }
      };
      socket.onclose = () => { if (!disposed) retry = window.setTimeout(connect, 3000); };
      socket.onerror = () => socket?.close();
    };
    connect();
    return () => { disposed = true; window.clearTimeout(retry); socket?.close(); };
  }, [token, activeId, loadCore, loadMessages]);

  const activeChat = useMemo(() => conversations.find((c) => c.id === activeId), [conversations, activeId]);
  const searchMembers = async (value) => {
    setQuery(value);
    try {
      const result = await api("/connect/members" + (value ? "?q=" + encodeURIComponent(value) : ""), token);
      setMembers(result || []);
    } catch (e) { setError(e.message); }
  };
  const startChat = async (member) => {
    setBusy(true); setError("");
    try {
      const result = await api("/connect/conversations", token, { method: "POST", body: JSON.stringify({ member_id: member.id }) });
      await loadCore(); setActiveId(result.id); setTab("messages");
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  };
  const sendFriend = async (member) => {
    setBusy(true); setError(""); setNotice("");
    try { await api("/connect/friends/request", token, { method: "POST", body: JSON.stringify({ recipient_id: member.id }) }); setNotice("Friend request sent."); await loadCore(); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
  };
  const respond = async (id, action) => {
    try { await api("/connect/friends/requests/" + id + "/respond?action=" + action, token, { method: "POST" }); await loadCore(); }
    catch (e) { setError(e.message); }
  };
  const createGroup = async (event) => {
    event.preventDefault(); setBusy(true); setError("");
    try {
      const result = await api("/connect/groups", token, { method: "POST", body: JSON.stringify({ name: groupName, description: groupDescription, member_ids: selectedMembers, is_private: true }) });
      setGroupName(""); setGroupDescription(""); setSelectedMembers([]);
      await loadCore(); setActiveId(result.conversation_id); setTab("messages"); setNotice("Group created.");
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  };
  const sendMessage = async (event) => {
    event.preventDefault();
    if (!draft.trim() || !activeId) return;
    const body = draft; setDraft(""); setError("");
    try {
      await api("/connect/conversations/" + activeId + "/messages", token, { method: "POST", body: JSON.stringify({ message: body }) });
      await Promise.all([loadMessages(activeId), loadCore()]);
    } catch (e) { setDraft(body); setError(e.message); }
  };

  return (
    <section className="connect-page">
      <header className="connect-heading">
        <div><span className="connect-eyebrow">TECHNOVA COMMUNITY</span><h1>Connect</h1><p>Find members, build friendships and collaborate in private or group chats.</p></div>
        <button className="connect-refresh" onClick={loadCore}><RefreshCw size={15}/> Refresh</button>
      </header>
      {error && <div className="connect-alert" role="alert">{error}<button onClick={() => setError("")} aria-label="Dismiss"><X size={15}/></button></div>}
      {notice && <div className="connect-notice">{notice}<button onClick={() => setNotice("")} aria-label="Dismiss"><X size={15}/></button></div>}
      <div className="connect-tabs">
        {[["messages","Messages",MessageCircle],["friends","Friends",Users],["discover","Find members",Search],["requests","Requests",UserPlus],["groups","Create group",Plus]].map(([key,label,Icon]) =>
          <button key={key} className={tab === key ? "active" : ""} onClick={() => setTab(key)}><Icon size={16}/>{label}{key === "requests" && requests.incoming.length > 0 && <b>{requests.incoming.length}</b>}</button>
        )}
      </div>
      {tab === "messages" && <div className="connect-chat-layout">
        <aside className="connect-conversations">
          <h2>Conversations</h2>
          {conversations.map((chat) => <button key={chat.id} className={"connect-conversation " + (activeId === chat.id ? "selected" : "")} onClick={() => setActiveId(chat.id)}>
            <span className="connect-avatar">{chat.type === "group" ? <Users size={18}/> : (chat.title || "M").slice(0,1).toUpperCase()}</span>
            <span className="connect-conversation-copy"><b>{chat.title}</b><small>{chat.last_message || (chat.type === "group" ? "Group conversation" : "Start a conversation")}</small></span>
          </button>)}
          {!conversations.length && <p className="connect-empty">No conversations yet. Find a member to start chatting.</p>}
        </aside>
        <div className="connect-chat">
          {activeChat ? <>
            <div className="connect-chat-top"><div><b>{activeChat.title}</b><small>{activeChat.type === "group" ? "Group conversation" : "Private conversation"}</small></div><span className="connect-private"><Shield size={14}/> Members only</span></div>
            <div className="connect-message-list">
              {messages.map((message) => <div key={message.id} className={"connect-message " + (message.sender_id === user?.id ? "mine" : "")}><small>{message.sender_id === user?.id ? "You" : message.sender_name}</small><p>{message.message}</p><time>{message.created_at ? new Date(message.created_at).toLocaleString() : ""}</time></div>)}
              {!messages.length && <div className="connect-empty">This conversation is ready. Send the first message.</div>}
            </div>
            <form className="connect-compose" onSubmit={sendMessage}><input value={draft} onChange={(e) => setDraft(e.target.value)} maxLength={4000} placeholder="Write a message..." aria-label="Message" /><button disabled={!draft.trim() || busy}><Send size={17}/><span>Send</span></button></form>
          </> : <div className="connect-chat-placeholder"><MessageCircle size={36}/><h2>Your TechNova conversations</h2><p>Select a conversation or find a member to start one.</p><button onClick={() => setTab("discover")}>Find members</button></div>}
        </div>
      </div>}
      {tab === "discover" && <div className="connect-panel"><div className="connect-search"><Search size={17}/><input value={query} onChange={(e) => searchMembers(e.target.value)} placeholder="Search by name, member ID or team..." /></div><div className="connect-member-grid">
        {members.map((member) => <article className="connect-member-card" key={member.id}><span className="connect-avatar large">{member.name.slice(0,1).toUpperCase()}</span><div className="connect-member-info"><b>{member.name}</b><small>{member.member_id} · {member.role}</small><small>{member.team} · {member.status}</small></div><div className="connect-member-actions">{member.status === "Active" ? <><button onClick={() => startChat(member)} disabled={busy}><MessageCircle size={15}/> Message</button><button className="subtle" onClick={() => sendFriend(member)} disabled={busy}><UserPlus size={15}/> Add friend</button></> : <small>Messaging unlocks after account approval.</small>}</div></article>)}
        {!members.length && <p className="connect-empty">No visible active members found.</p>}
      </div></div>}
      {tab === "friends" && <div className="connect-panel"><h2>Your friends</h2><div className="connect-member-grid">
        {friends.map((member) => <article className="connect-member-card" key={member.id}><span className="connect-avatar large">{member.name.slice(0,1).toUpperCase()}</span><div className="connect-member-info"><b>{member.name}</b><small>{member.member_id} · {member.role}</small><small>{member.team}</small></div><button onClick={() => startChat(member)} disabled={member.status !== "Active"}><MessageCircle size={15}/> Message</button></article>)}
        {!friends.length && <p className="connect-empty">Your accepted friends will appear here.</p>}
      </div></div>}
      {tab === "requests" && <div className="connect-panel"><h2>Incoming requests</h2>{requests.incoming.map((item) => <div className="connect-request" key={item.id}><div><b>{item.member?.name || "TechNova member"}</b><small>{item.member?.member_id} · {item.member?.team}</small></div><button onClick={() => respond(item.id,"accept")}>Accept</button><button className="subtle" onClick={() => respond(item.id,"reject")}>Decline</button></div>)}{!requests.incoming.length && <p className="connect-empty">No pending friend requests.</p>}<h2 className="connect-subheading">Sent requests</h2>{requests.outgoing.map((item) => <div className="connect-request" key={item.id}><div><b>{item.member?.name || "TechNova member"}</b><small>Request pending</small></div></div>)}</div>}
      {tab === "groups" && <div className="connect-panel connect-group-panel"><div><h2>Create a group</h2><p>Start a private group and invite active TechNova members.</p></div><form onSubmit={createGroup}><label>Group name<input required minLength={2} maxLength={80} value={groupName} onChange={(e) => setGroupName(e.target.value)} placeholder="e.g. Web Development Team"/></label><label>Description<textarea maxLength={500} value={groupDescription} onChange={(e) => setGroupDescription(e.target.value)} placeholder="What is this group for?"/></label><div className="connect-select-members"><b>Invite members</b>{members.filter((member) => member.status === "Active").map((member) => <label key={member.id}><input type="checkbox" checked={selectedMembers.includes(member.id)} onChange={(e) => setSelectedMembers((current) => e.target.checked ? [...current,member.id] : current.filter((id) => id !== member.id))}/><span>{member.name}<small>{member.member_id} · {member.team}</small></span></label>)}</div><button disabled={busy || !groupName.trim()}><Plus size={16}/> Create group</button></form><div className="connect-existing-groups"><h3>Your groups</h3>{groups.map((group) => <div key={group.id}><b>{group.name}</b><small>{group.member_ids.length} members</small></div>)}{!groups.length && <p className="connect-empty">Groups you create or join will appear here.</p>}</div></div>}
      <footer className="connect-footnote">Only active TechNova accounts can discover, message or join groups. Use block/report controls if a conversation becomes unwanted.</footer>
    </section>
  );
}
