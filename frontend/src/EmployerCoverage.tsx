import { useEffect, useState } from 'react';
import { Building2, CircleHelp, ExternalLink, RefreshCw } from 'lucide-react';
import { api } from './api';
import type { Employer } from './types';

const fmt = (d?: string | null) => d ? new Date(d).toLocaleString() : 'Never synchronized';
const statusText: Record<string,string> = {
  verified_live_api:'Verified public API', policy_unverified:'Access policy unverified', blocked_by_employer_waf:'Employer WAF blocked access',
  permitted_path_feed_unavailable:'Permitted path; no usable feed', no_documented_public_feed:'No documented public feed',
  manual_handoff_only:'Manual official-URL handoff only'
};

export default function EmployerCoverage({setError}:{setError:(message:string)=>void}) {
  const [items,setItems]=useState<Employer[]>([]); const [loading,setLoading]=useState(true); const [refreshing,setRefreshing]=useState(false); const [notice,setNotice]=useState('');
  const load=()=>api.employers().then(x=>setItems(x.items)).catch(e=>setError(e instanceof Error?e.message:'Could not load employer registry.')).finally(()=>setLoading(false));
  useEffect(()=>{void load();},[]);
  const toggle=async(employer:Employer)=>{try{await api.setEmployerEnabled(employer.id,!employer.enabled);await load();}catch(e){setError(e instanceof Error?e.message:'Could not update employer.');}};
  const refresh=async()=>{setRefreshing(true);setNotice('Discovery queued.');try{await new Promise(resolve=>window.setTimeout(resolve,30));setNotice('Discovery running.');const result=await api.refresh();setNotice(`Discovery ${result.status.replaceAll('_',' ')}: ${result.source_counts.success} returned jobs, ${result.source_counts.empty} valid empty, ${result.source_counts.failed} failed.`);await load();}catch(e){setNotice(e instanceof Error?e.message:'Discovery failed.');}finally{setRefreshing(false);}};
  const targets=items.filter(x=>x.registry_group==='target'); const examples=items.filter(x=>x.registry_group==='integration_example');
  const section=(title:string,rows:Employer[])=><section className="panel employer-panel"><div className="panel-head"><div><h3>{title}</h3><p>{rows.length} listed · official provenance recorded per employer</p></div>{title==='Target employers'&&<button className="primary-button" onClick={()=>void refresh()} disabled={refreshing}><RefreshCw size={15} className={refreshing?'spin-icon':''}/>{refreshing?'Refreshing…':'Refresh enabled feeds'}</button>}</div>{rows.map(e=><article className="employer-row" key={e.id}><div className="employer-icon"><Building2 size={17}/></div><div className="employer-main"><div className="employer-title"><b>{e.name}</b><span className="status-pill">{statusText[e.integration_status]??e.integration_status.replaceAll('_',' ')}</span></div><a href={e.career_url} target="_blank" rel="noreferrer">Official careers page <ExternalLink size={12}/></a><small>{e.provider??'ATS not identified'}{e.board_id?` · board ${e.board_id}`:' · no verified board ID'}</small><small>{e.source_provenance}</small></div><div className="employer-metrics"><b>{e.jobs_discovered}</b><small>open jobs</small><small>Last success: {fmt(e.last_successful_sync_at)}</small>{e.last_sync_error&&<small className="error-text">{e.last_sync_error}</small>}<button className="secondary-button" onClick={()=>void toggle(e)} disabled={!e.enabled&&e.integration_status!=='verified_live_api'}>{e.enabled?'Disable':'Enable'}</button></div></article>)}</section>;
  return <div className="coverage-page">{notice&&<div className="source-notice">{notice}</div>}<div className="fixture-note"><CircleHelp size={15}/> A career URL is verified separately from an automated integration. WAF blocks, missing APIs, and unsupported platforms stay visible; CareerOps does not bypass them.</div>{loading?<div className="loading">Loading employer registry…</div>:<>{section('Target employers',targets)}{section('Integration examples',examples)}</>}</div>;
}
