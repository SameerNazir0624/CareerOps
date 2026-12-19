import { useEffect, useState } from 'react';
import { ExternalLink, ShieldCheck, X } from 'lucide-react';
import { api } from './api';
import type { Application } from './types';

const fmt = (d?:string|null) => d ? new Date(d).toLocaleDateString(undefined,{month:'short',day:'numeric',year:'numeric'}) : 'Not submitted';
const titleCase = (s:string) => s.replaceAll('_',' ').replace(/\b\w/g,c=>c.toUpperCase());

export default function ApplicationDrawer({id,onClose}:{id:number;onClose:()=>void}) {
  const [detail,setDetail]=useState<Awaited<ReturnType<typeof api.applicationDetail>>|null>(null);
  const [error,setError]=useState('');
  useEffect(()=>{api.applicationDetail(id).then(setDetail).catch(e=>setError(e instanceof Error?e.message:'Could not load application details.'));},[id]);
  const application=detail?.application as (Application & {description:string})|undefined;
  return <div className="drawer-backdrop" onClick={onClose}><aside className="drawer" onClick={e=>e.stopPropagation()}>
    <div className="drawer-header"><div><span className="eyebrow">APPLICATION DETAILS</span><h2>{application?.job_title??'Loading…'}</h2><p>{application?.company}</p></div><button className="icon-button" onClick={onClose} aria-label="Close details"><X size={19}/></button></div>
    {error&&<p className="error-text">{error}</p>}{application&&<>
      <div className="drawer-section"><span className={`source-chip ${application.source_kind==='live'?'live':'fixture'}`}>{application.source_kind==='live'?'LIVE JOB':'DEVELOPMENT FIXTURE'}</span><span className={`status-pill ${application.status}`}>{titleCase(application.status)}</span></div>
      <div className="drawer-section"><h3>Job details</h3><p>{application.description||'The source did not provide a description.'}</p><a href={application.posting_url} target="_blank" rel="noreferrer">Open employer posting <ExternalLink size={13}/></a></div>
      <div className="drawer-section"><h3>Timeline</h3><div className="timeline">{detail?.events.map(event=><div className="timeline-event" key={event.id}><i/><div><b>{titleCase(event.event_type)}</b><p>{event.detail}</p><small>{fmt(event.created_at)}</small></div></div>)}</div></div>
      <div className="drawer-disclaimer"><ShieldCheck size={16}/>{application.source_kind==='fixture'?'Fixture record. No employer application was submitted.':'CareerOps does not submit applications in this milestone.'}</div>
    </>}
  </aside></div>;
}
