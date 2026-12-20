import { useCallback, useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { Activity, Bookmark, BriefcaseBusiness, Building2, Check, ChevronDown, CircleHelp, Clock3, Command, FileCheck2, KeyRound, Laptop, LayoutDashboard, ListTodo, MessageCircle, Search, Settings, ShieldCheck, Sparkles, UserRound, X } from 'lucide-react';
import { api, AuthRequiredError } from './api';
import ApplicationDrawer from './ApplicationDrawer';
import ApplicationWorkflows from './ApplicationWorkflows';
import AIAssistant from './AIAssistant';
import EmployerCoverage from './EmployerCoverage';
import EmployerCredentials from './EmployerCredentials';
import JobDiscovery from './JobDiscovery';
import LocalAgentSettings from './LocalAgentSettings';
import ProfileSettings from './ProfileSettings';
import CandidateKnowledge from './CandidateKnowledge';
import type { Application, Job, Summary, Task } from './types';

type Page = 'Overview' | 'Job discovery' | 'Employer coverage' | 'Applications' | 'Tasks & approvals' | 'AI assistant' | 'My career profile' | 'Credentials & sessions' | 'Settings' | 'Local Agent';
const nav: { label: Page; icon: typeof LayoutDashboard; path: string; nested?: boolean }[] = [
  { label: 'Overview', icon: LayoutDashboard, path: '/' },
  { label: 'Job discovery', icon: BriefcaseBusiness, path: '/discovery' },
  { label: 'Employer coverage', icon: Building2, path: '/coverage' },
  { label: 'Applications', icon: FileCheck2, path: '/applications' },
  { label: 'Tasks & approvals', icon: ListTodo, path: '/tasks' },
  { label: 'AI assistant', icon: MessageCircle, path: '/assistant' },
  { label: 'My career profile', icon: UserRound, path: '/profile' },
  { label: 'Credentials & sessions', icon: KeyRound, path: '/credentials' },
  { label: 'Local Agent', icon: Laptop, path: '/settings/local-agent' },
  { label: 'Settings', icon: Settings, path: '/settings' },
];
const pageFromPath = (pathname: string): Page => {
  const clean = pathname.replace(/\/+$/, '') || '/';
  return nav.find(item => item.path === clean)?.label ?? 'Overview';
};
const pathForPage = (p: Page): string => nav.find(item => item.label === p)?.path ?? '/';
const fmt = (d?: string | null) => d ? new Date(d).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' }) : 'Not submitted';
const titleCase = (s: string) => s.replaceAll('_', ' ').replace(/\b\w/g, c => c.toUpperCase());
const apiDocs = new URL('../docs', import.meta.env.VITE_API_BASE ?? 'http://localhost:8000/api').toString();

export default function App() {
  const [page, setPageState] = useState<Page>(() => pageFromPath(window.location.pathname));
  const setPage = useCallback((next: Page) => {
    setPageState(next);
    const target = pathForPage(next);
    if (window.location.pathname !== target) window.history.pushState({}, '', target);
  }, []);
  useEffect(() => {
    const onPop = () => setPageState(pageFromPath(window.location.pathname));
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [applications, setApplications] = useState<Application[]>([]);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [query, setQuery] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [selectedApp, setSelectedApp] = useState<number | null>(null);
  const [authNeeded, setAuthNeeded] = useState(false);
  const [loginPassword, setLoginPassword] = useState('');
  const [loginBusy, setLoginBusy] = useState(false);
  const inFlightRef = useRef(false);
  const load = useCallback(async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    setLoading(true); setError('');
    try {
      const s = await api.summary();
      setSummary(s);
      setLoading(false);
      // Load secondary workspace lists concurrently without blocking Overview shell
      void Promise.allSettled([api.jobs(query), api.applications(query), api.tasks()]).then(([jr, ar, tr]) => {
        if (jr.status === 'fulfilled') setJobs(jr.value.items);
        if (ar.status === 'fulfilled') setApplications(ar.value.items);
        if (tr.status === 'fulfilled') setTasks(tr.value.items);
      });
    } catch (e) {
      if (e instanceof AuthRequiredError) { setAuthNeeded(true); setError(''); }
      else setError(e instanceof Error ? e.message : 'Could not load CareerOps data.');
      setLoading(false);
    } finally {
      inFlightRef.current = false;
    }
  }, [query]);
  useEffect(() => { void load(); }, [load]);
  const act = async (work: () => Promise<unknown>) => { try { await work(); await load(); } catch (e) { if (e instanceof AuthRequiredError) setAuthNeeded(true); else setError(e instanceof Error ? e.message : 'Action failed.'); } };
  const pending = tasks.filter(t => t.status === 'pending');

  const signIn = async (event: FormEvent) => {
    event.preventDefault(); setLoginBusy(true); setError('');
    try { await api.login(loginPassword); setLoginPassword(''); setAuthNeeded(false); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : 'Sign in failed.'); }
    finally { setLoginBusy(false); }
  };

  if (authNeeded) return <LoginScreen password={loginPassword} setPassword={setLoginPassword} onSubmit={signIn} busy={loginBusy} error={error}/>;

  return <div className="app-shell">
    <aside className="sidebar">
      <div className="brand"><div className="brand-mark"><Command size={18}/></div><span>careerops</span><span className="beta">BETA</span></div>
      <div className="workspace-label">WORKSPACE</div><button className="workspace"><div className="workspace-avatar">C</div><span><b>Career workspace</b><small>Personal workspace</small></span><ChevronDown size={15}/></button>
      <div className="nav-label">WORKSPACE</div><nav>{nav.map(({label,icon:Icon,nested}) => {
        const agentBadge = label === 'Local Agent' && summary?.readiness ? (summary.readiness.local_agent_online ? 'Connected' : summary.readiness.local_agent_paired ? 'Offline' : 'Not paired') : null;
        return <button key={label} className={`nav-item ${nested ? 'nested' : ''} ${page === label ? 'active' : ''}`} onClick={() => setPage(label)}><Icon size={17}/><span>{label}</span>{label === 'Tasks & approvals' && pending.length > 0 && <em>{pending.length}</em>}{agentBadge && <em className={`nav-agent-status ${agentBadge === 'Connected' ? 'online' : ''}`}>{agentBadge}</em>}</button>;
      })}</nav>
      <div className="sidebar-bottom"><div className="privacy-card"><div className="privacy-icon"><ShieldCheck size={16}/></div><b>Your data stays yours</b><p>AI runs only when you ask.</p><button onClick={() => setPage('Settings')}>Privacy settings <span>→</span></button></div><a className="help-link" href={apiDocs}><CircleHelp size={16}/> Help & API documentation</a><div className="profile-row"><div className="profile-avatar">JD</div><div><b>Job seeker</b><small>Candidate profile</small></div></div></div>
    </aside>
    <main className="main-area">
      <header className="topbar"><div className="breadcrumb">Workspace <span>/</span> <b>{page}</b></div><div className="top-actions"><div className="sync-status"><span></span> Private workspace</div><a className="icon-button" aria-label="API documentation" href={apiDocs}><CircleHelp size={18}/></a><button className="small-action" onClick={()=>{api.logout();setAuthNeeded(true);}}>Sign out</button><div className="profile-avatar tiny">JD</div></div></header>
      <div className="content">
        <div className="page-heading"><div><div className="eyebrow">YOUR CAREER WORKSPACE <span>·</span> EVIDENCE FIRST</div><h1>{page === 'Overview' ? 'Career overview' : page}</h1><p>{page === 'Overview' ? 'A clear view of your search, progress, and next steps.' : descriptions[page]}</p></div><div className="heading-actions"><span className="fixture-pill"><span/> LIVE + FIXTURE SOURCES</span></div></div>
        {error && <div className="alert"><CircleHelp size={17}/><span>{error}</span><button onClick={() => setError('')} aria-label="Dismiss error"><X size={16}/></button></div>}
        {loading && !summary ? <div className="loading"><div className="spinner"/>Loading your workspace…</div> : !summary ? <div className="empty-state"><h2>Could not reach the API</h2><p>Start CareerOps locally, then try again.</p><button className="secondary-button" onClick={() => void load()}>Retry connection</button></div> : <>
          {page === 'Overview' && <Overview summary={summary} jobs={jobs} tasks={pending} openPage={setPage} onJob={(j,action) => act(() => api.jobAction(j.id, action))} onApp={setSelectedApp}/>}
          {page === 'Job discovery' && <JobDiscovery initialJobs={jobs} onPrepare={job => { void (async()=>{try { await api.createWorkflow(job.id<0?{linkedin_job_id:-job.id}:{job_id:job.id}); await load(); setPage('Applications'); } catch(e) { setError(e instanceof Error?e.message:'Could not prepare application draft.'); }})(); }} setError={setError} />}
          {page === 'Employer coverage' && <EmployerCoverage setError={setError}/> }
          {page === 'Applications' && <><Applications data={applications} query={query} setQuery={setQuery} onSelect={setSelectedApp} onStatus={(id,status) => { const url=['interview','offer','rejected'].includes(status)?window.prompt('Enter an HTTPS source URL for this candidate-reported outcome:')??'':undefined; return act(() => api.status(id,status,url)); }}/><ApplicationWorkflows jobs={jobs} onError={setError}/></>}
          {page === 'Tasks & approvals' && <Tasks data={tasks} onResolve={id => act(() => api.resolveTask(id))} />}
          {page === 'AI assistant' && <AIAssistant />}
          {page === 'My career profile' && <CandidateKnowledge />}
          {page === 'Credentials & sessions' && <EmployerCredentials setError={setError} />}
          {page === 'Settings' && <ProfileSettings setError={setError}/>}
          {page === 'Local Agent' && <LocalAgentSettings />}
        </>}
        <footer><span>CareerOps <b>·</b> Precision in every application</span><span><i/> Local workspace <b>·</b> v0.1.0</span></footer>
      </div>
    </main>
    {selectedApp !== null && <ApplicationDrawer id={selectedApp} onClose={() => setSelectedApp(null)} />}
  </div>;
}

const descriptions: Record<Page, string> = { Overview: '', 'Job discovery': 'Explore and evaluate roles for your next move.', 'Employer coverage': 'See verified career sources, integration coverage, and access limitations.', Applications: 'Track every opportunity from preparation to outcome.', 'Tasks & approvals': 'Resolve open questions and continue your workflows.', 'AI assistant': 'Ask questions grounded in your saved CareerOps records.', 'My career profile': 'Review source-backed career facts and manage your current goals.', 'Credentials & sessions': 'Manage locally encrypted employer credentials and reusable browser sessions.', Settings: 'Manage your local profile, integrations, and data.', 'Local Agent': 'Pair and manage your Windows Local Agent for DPAPI credentials and visible Chrome automation.' };

function LoginScreen({password,setPassword,onSubmit,busy,error}:{password:string;setPassword:(value:string)=>void;onSubmit:(event:FormEvent)=>void;busy:boolean;error:string}) {
  return <main className="login-screen"><form className="login-card" onSubmit={onSubmit}><div className="brand-mark login-mark"><Command size={18}/></div><span className="eyebrow">PRIVATE CAREER WORKSPACE</span><h1>Sign in to CareerOps</h1><p>Your candidate profile and application history are protected.</p><label>Workspace access password<input type="password" autoComplete="current-password" value={password} onChange={e=>setPassword(e.target.value)} required maxLength={512}/></label>{error&&<div className="alert"><CircleHelp size={16}/><span>{error}</span></div>}<button className="primary-button" disabled={busy}>{busy?'Signing in…':'Sign in'}</button><small>No public default account is configured.</small></form></main>;
}

function Overview({summary:s,jobs,tasks,openPage,onJob,onApp}:{summary:Summary;jobs:Job[];tasks:Task[];openPage:(p:Page)=>void;onJob:(j:Job,a:'save'|'dismiss')=>void;onApp:(id:number)=>void}) {
  const metrics = [
    {label:'Jobs discovered',value:s.discovered_jobs,detail:'In your workspace',icon:BriefcaseBusiness,tone:'blue'},
    {label:'Eligibility',value:'—',detail:'Profile required for evaluation',icon:Sparkles,tone:'purple'},
    {label:'Applications',value:s.applications_prepared+s.applications_submitted,detail:`${s.applications_prepared} prepared · ${s.applications_submitted} submitted`,icon:FileCheck2,tone:'green'},
    {label:'Pending tasks',value:s.pending_tasks,detail:'Need your attention',icon:Clock3,tone:'amber'},
  ];
  const r = s.readiness;
  const readinessSteps: { label: string; ok: boolean; target: Page; action: string }[] = [
    { label: 'Resume stored and integrity verified', ok: Boolean(r?.resume_stored && r?.resume_integrity_verified), target: 'My career profile', action: 'Open Resume Manager' },
    { label: 'Candidate knowledge processed', ok: Boolean(r?.knowledge_processed), target: 'My career profile', action: 'Review facts' },
    { label: 'Local Agent paired', ok: Boolean(r?.local_agent_paired), target: 'Local Agent', action: 'Pair computer' },
    { label: 'Local Agent online', ok: Boolean(r?.local_agent_online), target: 'Local Agent', action: 'Check agent' },
    { label: 'Ready to start an application', ok: Boolean(r?.ready_for_application), target: 'Applications', action: 'Open applications' },
  ];
  return <>
    <div className="callout"><div className="callout-icon"><ShieldCheck size={18}/></div><div><b>Evidence first. Always.</b><p>Your profile facts stay in your control. Applications pause whenever information needs your confirmation.</p></div><button onClick={()=>openPage('Settings')}>How it works <span>→</span></button></div>
    <section className="metric-grid">{metrics.map(({label,value,detail,icon:Icon,tone})=><article className="metric-card" key={label}><div className={`metric-icon ${tone}`}><Icon size={17}/></div><div className="metric-label">{label}<CircleHelp size={13}/></div><div className="metric-value">{value}</div><div className="metric-detail">{detail}</div></article>)}</section>
    <section className="panel readiness-panel" aria-label="System readiness">
      <div className="panel-head"><div><h3>System readiness</h3><p>Each prerequisite is verified independently before starting an application.</p></div><span className={`settings-status ${r?.ready_for_application ? '' : 'off'}`}>{r?.ready_for_application ? 'READY' : 'SETUP INCOMPLETE'}</span></div>
      <div className="readiness-list">{readinessSteps.map(step => <div key={step.label} className="readiness-item"><span className={`readiness-dot ${step.ok ? 'ok' : 'pending'}`}>{step.ok ? <Check size={12}/> : <Clock3 size={12}/>}</span><b>{step.label}</b><span className={`settings-status ${step.ok ? '' : 'off'}`}>{step.ok ? 'VERIFIED' : 'PENDING'}</span><button type="button" className="text-button" onClick={() => openPage(step.target)}>{step.action} <span>→</span></button></div>)}</div>
    </section>
    <div className="section-title-row"><div><h2>Search overview</h2><p>Your activity and pipeline at a glance</p></div><span className="muted-tag">All time</span></div>
    <div className="overview-grid"><section className="panel funnel-panel"><div className="panel-head"><div><h3>Application funnel</h3><p>Progress across your opportunities</p></div><button className="text-button" onClick={()=>openPage('Applications')}>View applications <span>→</span></button></div><div className="funnel-summary"><div><b>{s.applications_prepared+s.applications_submitted}</b><span>Total tracked</span></div><div className="funnel-stat"><span className="dot applied"/>Applied <b>{s.applications_submitted}</b></div><div className="funnel-stat"><span className="dot interview"/>Interview <b>{s.interviews}</b></div><div className="funnel-stat"><span className="dot offer"/>Offer <b>{s.offers}</b></div></div><Funnel data={s.funnel}/><div className="funnel-legend"><span><i className="dot prepared"/> Prepared</span><span><i className="dot applied"/> Submitted</span><span><i className="dot interview"/> Interview</span><span><i className="dot offer"/> Offer</span><span><i className="dot rejected"/> Rejected</span></div></section>
      <section className="panel activity-panel"><div className="panel-head"><div><h3>Recent activity</h3><p>A timeline of your progress</p></div></div>{s.recent_activity.length ? <div className="activity-list">{s.recent_activity.slice(0,4).map((event,i)=><button className="activity-item" key={event.id} onClick={()=>onApp(event.application_id)}><div className={`activity-icon a${i}`}><Activity size={15}/></div><div><b>{event.detail}</b><small>{event.company} · {event.job_title}</small></div><time>{fmt(event.created_at)}</time></button>)}</div> : <p className="subtle-empty">No activity yet.</p>}</section></div>
    <div className="section-title-row lower-title"><div><h2>Next best actions</h2><p>Keep your search moving forward</p></div><button className="text-button" onClick={()=>openPage('Tasks & approvals')}>View all tasks <span>→</span></button></div>
    <div className="bottom-grid"><section className="panel tasks-panel"><div className="panel-head"><div><h3>Needs your attention <span className="count-badge">{tasks.length}</span></h3><p>Resolve these to continue</p></div></div>{tasks.slice(0,2).map(task=><div className="task-row" key={task.id}><div className="task-mark"><Clock3 size={16}/></div><div className="task-info"><b>{task.title}</b><small>{task.company} · {task.job_title}</small></div><button className="small-action" onClick={()=>openPage('Tasks & approvals')}>Review task</button></div>)}{tasks.length===0&&<p className="subtle-empty">You're all caught up.</p>}</section>
      <section className="panel recommendation-panel"><div className="recommend-header"><div className="recommend-mark"><Sparkles size={17}/></div><span>ROLE TO REVIEW</span></div>{jobs[0] ? <><h3>{jobs[0].title}</h3><p className="recommend-company">{jobs[0].company} <span>·</span> {jobs[0].location}</p><p className="recommend-reason">{jobs[0].eligibility.reasons[0] ?? 'Review this posting and its requirements.'}</p><div className="recommend-footer"><div className="match"><b>{jobs[0].eligibility.profile_required ? 'Profile required' : titleCase(jobs[0].eligibility.eligibility)}</b><span>{jobs[0].source_kind === 'fixture' ? 'fixture record' : 'live record'}</span></div><button className="small-action" onClick={()=>openPage('Job discovery')}>View role <span>→</span></button><button className="save-mini" aria-label="Save role" onClick={()=>onJob(jobs[0],'save')}><Bookmark size={15}/></button></div></> : <p className="subtle-empty">No open roles to review.</p>}</section></div>
  </>;
}
function Funnel({data}:{data:{status:string;count:number}[]}) {const colors:Record<string,string>={prepared:'#a5b5d3',submitted:'#6c8df5',interview:'#39aa89',offer:'#ab8cec',rejected:'#e5989a',withdrawn:'#bec5d0'};const max=Math.max(1,...data.map(x=>x.count));return <div className="funnel-chart" aria-label="Application status breakdown">{data.length?data.map(x=><div key={x.status} className="funnel-row"><span>{titleCase(x.status)}</span><div className="bar-track"><div style={{width:`${Math.max(6,x.count/max*100)}%`,background:colors[x.status]??'#a5b5d3'}}/></div><b>{x.count}</b></div>):<p className="subtle-empty">Status breakdown will appear as applications are tracked.</p>}</div>}

function Applications({data,query,setQuery,onSelect,onStatus}:{data:Application[];query:string;setQuery:(q:string)=>void;onSelect:(id:number)=>void;onStatus:(id:number,s:string)=>void}) {
  const [filter,setFilter]=useState('all'); const shown=data.filter(a=>filter==='all'||a.status===filter);
  return <section className="panel list-panel"><div className="list-toolbar"><div className="search-box"><Search size={16}/><input aria-label="Search applications" value={query} onChange={e=>setQuery(e.target.value)} placeholder="Search companies or roles"/></div><select className="select-control" value={filter} onChange={e=>setFilter(e.target.value)} aria-label="Filter application status"><option value="all">All statuses</option>{['prepared','submitted','interview','offer','rejected','withdrawn'].map(x=><option key={x} value={x}>{titleCase(x)}</option>)}</select><span className="results-count">{shown.length} applications</span></div><div className="fixture-note"><CircleHelp size={15}/> Outcome updates are candidate-reported and remain unverified. Submission requires employer confirmation.</div>{shown.length? <div className="table-wrap"><table><thead><tr><th>ROLE / COMPANY</th><th>STATUS</th><th>SOURCE</th><th>LAST ACTIVITY</th><th>UPDATE</th></tr></thead><tbody>{shown.map(a=><tr key={a.id} onClick={()=>onSelect(a.id)}><td><b>{a.job_title}</b><small>{a.company} · {a.location}</small></td><td><span className={`status-pill ${a.status}`}>{titleCase(a.status)}</span>{a.status!=='prepared'&&<small className="candidate-reported">Candidate reported · unverified</small>}</td><td><span className={`source-chip ${a.source_kind==='live'?'live':'fixture'}`}>{a.source_kind==='live'?'LIVE':'FIXTURE'}</span></td><td>{fmt(a.last_activity_at)}</td><td onClick={e=>e.stopPropagation()}><select className="inline-select" value={a.status} aria-label={`Change ${a.job_title} status`} onChange={e=>onStatus(a.id,e.target.value)}><option value="prepared">Prepared</option><option value="submitted" disabled>Submitted (confirmation required)</option><option value="interview">Interview (reported)</option><option value="offer">Offer (reported)</option><option value="rejected">Rejected (reported)</option><option value="withdrawn">Withdrawn</option></select></td></tr>)}</tbody></table></div>:<div className="empty-state"><h2>No applications found</h2><p>Prepared applications will appear here.</p></div>}</section>;
}
function Tasks({data,onResolve}:{data:Task[];onResolve:(id:number)=>void}) {const open=data.filter(t=>t.status==='pending'); const resolved=data.filter(t=>t.status==='resolved');return <><div className="task-intro"><div className="task-intro-icon"><ShieldCheck size={20}/></div><div><b>You're in control of every answer.</b><p>Marking a task reviewed does not verify a candidate fact or authorize an application submission.</p></div></div><section className="panel list-panel task-list-panel"><div className="panel-head"><div><h3>Open tasks <span className="count-badge">{open.length}</span></h3><p>Information needed before an application can continue</p></div></div>{open.map(t=><article className="pending-task" key={t.id}><div className="task-mark"><Clock3 size={17}/></div><div className="task-info"><b>{t.title}</b><small>{t.company} · {t.job_title}</small><p>{t.description}</p></div><button className="primary-button compact" onClick={()=>onResolve(t.id)}>Mark reviewed <Check size={15}/></button></article>)}{open.length===0&&<div className="empty-state"><h2>All caught up</h2><p>No open tasks need your attention.</p></div>}</section>{resolved.length>0&&<section className="panel resolved-panel"><h3>Recently reviewed</h3>{resolved.map(t=><div className="resolved-row" key={t.id}><Check size={15}/><span>{t.title}</span><small>{fmt(t.created_at)}</small></div>)}</section>}</>}
