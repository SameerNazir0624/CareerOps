import { useCallback, useEffect, useRef, useState } from 'react';
import { AlertCircle, Bot, MessageCircle, Plus, RefreshCw, Send, Sparkles, UserRound } from 'lucide-react';
import { api, type AIConversation, type AIMessage } from './api';

export default function AIAssistant() {
  const [conversations, setConversations] = useState<AIConversation[]>([]);
  const [conversationId, setConversationId] = useState<number | null>(null);
  const [messages, setMessages] = useState<AIMessage[]>([]);
  const [draft, setDraft] = useState('');
  const [failed, setFailed] = useState<{message:string;id:number|null}|null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const endRef = useRef<HTMLDivElement>(null);

  const refreshConversations = useCallback(async () => {
    const result = await api.aiConversations();
    setConversations(result.items);
    return result.items;
  }, []);

  const selectConversation = useCallback(async (id:number) => {
    setConversationId(id); setError(''); setFailed(null); setMessages([]);
    try { const result = await api.aiConversation(id); setMessages(result.messages); }
    catch (e) { setError(e instanceof Error ? e.message : 'Could not load this conversation.'); }
  }, []);

  useEffect(() => {
    let active = true;
    void api.aiConversations().then(result => {
      if (!active) return;
      setConversations(result.items);
      if (result.items[0]) void selectConversation(result.items[0].id);
    }).catch(e => { if (active) setError(e instanceof Error ? e.message : 'Could not load conversation history.'); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [selectConversation]);

  useEffect(() => { endRef.current?.scrollIntoView({ behavior:'smooth', block:'end' }); }, [messages,busy]);

  const newConversation = async () => {
    setError(''); setFailed(null); setBusy(true);
    try {
      const result = await api.createAIConversation();
      setConversations(current => [result, ...current]); setConversationId(result.id); setMessages([]);
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not create a conversation.'); }
    finally { setBusy(false); }
  };

  const submit = async (value:string, retryId?:number|null) => {
    const prompt = value.trim();
    if (!prompt || busy) return;
    let id = conversationId;
    setError(''); setBusy(true); setFailed(null);
    try {
      if (id === null) {
        const created = await api.createAIConversation();
        id = created.id; setConversationId(id); setConversations(current => [created,...current]);
      }
      if (retryId) {
        const answer = await api.retryAIMessage(id,retryId);
        setMessages(current => [...current,answer]);
      } else {
        setMessages(current => [...current,{id:-Date.now(),role:'user',content:prompt,created_at:new Date().toISOString()}]);
        const answer = await api.sendAIMessage(id,prompt);
        setMessages(current => [...current,answer]); setDraft('');
      }
      await refreshConversations(); setFailed(null);
    } catch (e) {
      const message = e instanceof Error ? e.message : 'The assistant could not answer. Your CareerOps records remain available.';
      setError(message); setFailed({message:prompt,id:null});
      if (id !== null) {
        try {
          const history = await api.aiConversation(id);
          setMessages(history.messages);
          const last = history.messages.at(-1);
          if (last?.role === 'user' && last.content === prompt) setFailed({message:prompt,id:last.id});
          await refreshConversations();
        } catch { /* Keep the explicit resend option if history is temporarily unavailable. */ }
      }
    } finally { setBusy(false); }
  };

  return <section className="assistant-layout">
    <aside className="panel assistant-history">
      <div className="assistant-history-head"><div><h2>Conversations</h2><p>Your private assistant history</p></div><button className="primary-button compact" onClick={() => void newConversation()} disabled={busy} aria-label="New conversation"><Plus size={15}/> New</button></div>
      {loading ? <div className="loading">Loading conversations…</div> : conversations.length === 0 ? <p className="assistant-history-empty">Your conversations will appear here.</p> : <div className="assistant-conversation-list">{conversations.map(item=><button key={item.id} disabled={busy} className={`assistant-conversation ${conversationId===item.id?'selected':''}`} onClick={()=>void selectConversation(item.id)}><b>{item.title || 'New conversation'}</b><small>{item.last_message || 'No messages yet'}</small></button>)}</div>}
    </aside>
    <div className="panel assistant-chat">
      <div className="assistant-chat-head"><div className="assistant-avatar"><Sparkles size={17}/></div><div><h2>CareerOps Assistant</h2><p>Answers grounded in your saved workspace records</p></div><span className="assistant-budget-note">OpenRouter free route</span></div>
      <div className="assistant-messages" aria-live="polite">
        {messages.length === 0 && <div className="assistant-empty"><div className="assistant-empty-icon"><MessageCircle size={22}/></div><h3>Ask about your job search</h3><p>I use a small, read-only selection of your CareerOps records. Candidate-reported details stay labeled as self-reported.</p><div className="assistant-examples"><button onClick={()=>setDraft('Which jobs have I saved, and what are their match explanations?')}>Which saved jobs have match explanations?</button><button onClick={()=>setDraft('What are my pending tasks and which application do they relate to?')}>What tasks are waiting for me?</button><button onClick={()=>setDraft('Summarize my application statuses and identify any candidate-reported outcomes.')}>Summarize my application statuses</button></div></div>}
        {messages.map(message=><article key={message.id} className={`assistant-message ${message.role}`}><div className="assistant-message-icon">{message.role==='assistant'?<Bot size={16}/>:<UserRound size={16}/>}</div><div className="assistant-message-body"><div className="assistant-message-label">{message.role==='assistant'?'CareerOps Assistant':'You'}</div><p>{message.content}</p>{message.model&&<small>Model route: {message.model}</small>}</div></article>)}
        {busy&&<div className="assistant-thinking"><span className="spinner"/> Checking your workspace records…</div>}
        <div ref={endRef}/>
      </div>
      {error&&<div className="assistant-error" role="alert"><AlertCircle size={16}/><span>{error}</span></div>}
      {failed&&<div className="assistant-retry"><span>The request did not complete. Retry is sent only when you choose it.</span><button className="secondary-button" disabled={busy} onClick={()=>void submit(failed.message,failed.id)}><RefreshCw size={14}/> Retry request</button></div>}
      <form className="assistant-compose" onSubmit={event=>{event.preventDefault();void submit(draft);}}><textarea aria-label="Message CareerOps Assistant" maxLength={2000} rows={2} value={draft} onChange={event=>setDraft(event.target.value)} placeholder="Ask about jobs, applications, tasks, or employer coverage…" disabled={busy}/><div className="assistant-compose-foot"><small>{draft.length}/2000 · Your question and selected workspace facts go to OpenRouter free models.</small><button className="primary-button" disabled={busy||!draft.trim()}><Send size={15}/> Send</button></div></form>
    </div>
  </section>;
}
