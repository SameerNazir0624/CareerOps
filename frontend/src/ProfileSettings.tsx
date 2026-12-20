import { FormEvent, ReactNode, useEffect, useState } from 'react';
import { ShieldCheck, X } from 'lucide-react';
import { api } from './api';
import type { CandidateProfile } from './types';

const blank: CandidateProfile = { display_name:'', target_roles:[], preferred_locations:[], years_experience:null, skills:[], education:[], employment_history:[], work_authorization:null, salary_min:null, salary_max:null, verified_facts:[] };
const factLabels: Record<string,string> = {target_roles:'Target roles',preferred_locations:'Preferred locations',years_experience:'Years of experience',skills:'Skills',education:'Education',employment_history:'Employment history',work_authorization:'Work authorization',salary_min:'Minimum salary',salary_max:'Maximum salary'};

export default function ProfileSettings({setError}:{setError:(message:string)=>void}) {
  const [profile,setProfile]=useState<CandidateProfile>(blank); const [loading,setLoading]=useState(true); const [saving,setSaving]=useState(false); const [notice,setNotice]=useState(''); const [aiStatus,setAiStatus]=useState<{provider:string;model:string;configured:boolean;requests_remaining:number;reserved_tokens_remaining:number}|null>(null);
  const loadProfile=()=>{setLoading(true);return api.profile().then(result=>{
    const next={...blank,display_name:result.profile.display_name};
    const verified:string[]=[];
    for(const [key,fact] of Object.entries(result.facts)){
      if(key in next && key!=='verified_facts') (next as any)[key]=fact.value;
      if(fact.verification_status==='verified') verified.push(key);
    }
    setProfile({...next,verified_facts:verified});
  }).catch(e=>setError(e instanceof Error?e.message:'Could not load candidate profile.')).finally(()=>setLoading(false));};
  useEffect(()=>{void loadProfile();},[setError]);
  useEffect(()=>{api.aiStatus().then(setAiStatus).catch(()=>setAiStatus(null));},[]);
  const set=(key:keyof CandidateProfile,value:unknown)=>setProfile(old=>({...old,[key]:value}));
  const toggleVerified=(key:string)=>setProfile(old=>({...old,verified_facts:old.verified_facts.includes(key)?old.verified_facts.filter(x=>x!==key):[...old.verified_facts,key]}));
  const submit=async(event:FormEvent)=>{event.preventDefault();setSaving(true);setNotice('');try{await api.saveProfile(profile);setNotice('Profile saved. Checked facts are self-reported and marked by you.');}catch(e){setError(e instanceof Error?e.message:'Could not save profile.');}finally{setSaving(false);}};
  const autofill=async()=>{setSaving(true);setNotice('');try{const res=await api.autofillProfileFromKnowledge();await loadProfile();setNotice(res.updated_fields.length?`Populated from confirmed resume facts: ${res.updated_fields.join(', ')}. Review and save any edits.`:'No new confirmed resume facts to populate.');}catch(e){setError(e instanceof Error?e.message:'Could not populate profile from confirmed facts.');}finally{setSaving(false);}};
  return <div className="settings-grid"><section className="panel settings-panel profile-editor-panel"><div className="panel-head"><div><h3>Candidate profile</h3><p>Facts power transparent, deterministic eligibility checks.</p></div><span className={`settings-status ${loading?'off':''}`}>{loading?'LOADING':'PRIVATE PROFILE'}</span></div>{loading?<div className="loading">Loading candidate profile…</div>:<form onSubmit={submit} className="profile-form">
    <label>Display name<input maxLength={160} value={profile.display_name} onChange={e=>set('display_name',e.target.value)} placeholder="Optional"/></label>
    <div className="profile-fields-two"><ProfileList label="Target roles" value={profile.target_roles} onChange={v=>set('target_roles',v)} /><ProfileList label="Preferred locations" value={profile.preferred_locations} onChange={v=>set('preferred_locations',v)} /></div>
    <label>Years of experience<input type="number" min="0" max="70" step="0.5" value={profile.years_experience??''} onChange={e=>set('years_experience',e.target.value===''?null:Number(e.target.value))} placeholder="Unknown"/><Verify keyName="years_experience" checked={profile.verified_facts.includes('years_experience')} onChange={()=>toggleVerified('years_experience')}/></label>
    <ProfileList label="Skills" value={profile.skills} onChange={v=>set('skills',v)} verify={<Verify keyName="skills" checked={profile.verified_facts.includes('skills')} onChange={()=>toggleVerified('skills')}/>}/>
    <div className="profile-fields-two"><ProfileList label="Education" value={profile.education} onChange={v=>set('education',v)} verify={<Verify keyName="education" checked={profile.verified_facts.includes('education')} onChange={()=>toggleVerified('education')}/>}/><ProfileList label="Employment history" value={profile.employment_history} onChange={v=>set('employment_history',v)} verify={<Verify keyName="employment_history" checked={profile.verified_facts.includes('employment_history')} onChange={()=>toggleVerified('employment_history')}/>}/></div>
    <label>Work authorization<input maxLength={500} value={profile.work_authorization??''} onChange={e=>set('work_authorization',e.target.value||null)} placeholder="Optional; enter only if you choose"/><Verify keyName="work_authorization" checked={profile.verified_facts.includes('work_authorization')} onChange={()=>toggleVerified('work_authorization')}/></label>
    <div className="profile-fields-two"><label>Minimum salary<input type="number" min="0" value={profile.salary_min??''} onChange={e=>set('salary_min',e.target.value===''?null:Number(e.target.value))} placeholder="Optional"/><Verify keyName="salary_min" checked={profile.verified_facts.includes('salary_min')} onChange={()=>toggleVerified('salary_min')}/></label><label>Maximum salary<input type="number" min="0" value={profile.salary_max??''} onChange={e=>set('salary_max',e.target.value===''?null:Number(e.target.value))} placeholder="Optional"/><Verify keyName="salary_max" checked={profile.verified_facts.includes('salary_max')} onChange={()=>toggleVerified('salary_max')}/></label></div>
    <div className="profile-disclosure"><ShieldCheck size={16}/><span>Checking a fact means you self-confirmed its accuracy. CareerOps records that source; it does not independently verify documents.</span></div>
    {notice&&<div className="success-notice">{notice}</div>}<div className="workflow-actions"><button className="primary-button" type="submit" disabled={saving}>{saving?'Saving…':'Save candidate profile'}</button><button className="secondary-button" type="button" disabled={saving} onClick={()=>void autofill()}>Populate from confirmed resume facts</button></div>
  </form>}</section>
  <section className="panel settings-panel"><div className="panel-head"><div><h3>AI provider</h3><p>AI features run only when you request them.</p></div><span className={`settings-status ${aiStatus?.configured?'':'off'}`}>{aiStatus?.configured?'KEY CONFIGURED':'UNAVAILABLE'}</span></div><p className="settings-copy">The assistant sends your question and a bounded selection of workspace records to OpenRouter. Relevant candidate profile facts are labeled as self-reported. The backend keeps the API key private and uses the free route without paid fallbacks.</p><div className="provider-row"><div className="provider-icon openrouter">O</div><div><b>OpenRouter</b><small>{aiStatus?.configured?`Server key is set · ${aiStatus.model}`:aiStatus?'No backend key configured':'Status unavailable'}</small></div><span className="provider-free">{aiStatus?`${aiStatus.requests_remaining} requests · ${aiStatus.reserved_tokens_remaining.toLocaleString()} tokens left today`:'Daily budget status unavailable'}</span></div></section>
  <section className="panel settings-panel privacy-settings"><div className="panel-head"><div><h3>Privacy & data</h3><p>Candidate and application records are behind the workspace access gate.</p></div></div><div className="privacy-line"><ShieldCheck size={18}/><div><b>Private API access</b><p>Production requires a scrypt password hash and signed-session secret. No default account is created.</p></div><span className="settings-status">ACCESS GATED</span></div><div className="privacy-line"><X size={18}/><div><b>Employer application portals</b><p>Discovery is read-only. CareerOps never submits an application or sends a referral message in this milestone.</p></div><span className="settings-status off">NOT CONNECTED</span></div></section></div>;
}

const parseLines=(raw:string)=>raw.split('\n').map(x=>x.trim()).filter(Boolean);
function ProfileList({label,value,onChange,verify}:{label:string;value:string[];onChange:(value:string[])=>void;verify?:ReactNode}){
  const [text,setText]=useState(()=>Array.isArray(value)?value.join('\n'):'');
  useEffect(()=>{
    const incoming=Array.isArray(value)?value:[];
    if(incoming.join('\n')!==parseLines(text).join('\n')) setText(incoming.join('\n'));
  },[value]);
  return <label>{label}<textarea rows={3} value={text} onChange={e=>{const raw=e.target.value;setText(raw);onChange(parseLines(raw));}} placeholder="One item per line"/>{verify}</label>;
}
function Verify({keyName,checked,onChange}:{keyName:string;checked:boolean;onChange:()=>void}){return <span className="verify-control"><input type="checkbox" checked={checked} onChange={onChange}/><span>Self-confirm {factLabels[keyName]}</span></span>}
