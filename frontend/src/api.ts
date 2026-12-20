import type { Application, ApplicationWorkflow, CandidateProfile, CareerPreferences, Employer, Job, KnowledgeBaseData, SearchPreferences, Summary, Task, Source } from './types';

const base = (import.meta.env.VITE_API_BASE as string | undefined) ?? 'http://localhost:8000/api';
const tokenKey = 'careerops-session';

export class AuthRequiredError extends Error {}

async function request<T>(path: string, options?: RequestInit, unauthenticated = false): Promise<T> {
  const token = sessionStorage.getItem(tokenKey);
  const response = await fetch(`${base}${path}`, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(token && !unauthenticated ? { Authorization: `Bearer ${token}` } : {}), ...options?.headers },
  });
  if (response.status === 401 && path !== '/auth/login') throw new AuthRequiredError('Sign in to access your private CareerOps workspace.');
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail ?? `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

export const api = {
  login: async (password: string) => {
    const result = await request<{ access_token: string; expires_in: number }>('/auth/login', { method: 'POST', body: JSON.stringify({ password }) }, true);
    sessionStorage.setItem(tokenKey, result.access_token);
    return result;
  },
  logout: () => sessionStorage.removeItem(tokenKey),
  summary: () => request<Summary>('/summary'),
  jobs: (q = '', filters: { company?: string; location?: string; title?: string; source?: string; employment_type?: string; required_years_max?: string; skills?: string; published_since?: string; target_roles?: string; preferred_locations?: string } = {}) => {
    const params = new URLSearchParams({ q });
    for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
    return request<{ items: Job[]; count: number; profile_configured: boolean; data_label: string }>(`/jobs?${params}`);
  },
  jobAction: (id: number, action: 'save' | 'dismiss') => request(`/jobs/${id}/${action}`, { method: 'POST' }),
  sources: () => request<{ items: Source[]; count: number }>('/sources'),
  employers: () => request<{ items: Employer[]; count:number }>('/employers'),
  setEmployerEnabled: (id:number,enabled:boolean) => request(`/employers/${id}/enabled`,{method:'PATCH',body:JSON.stringify({enabled})}),
  searchPreferences: () => request<SearchPreferences>('/search-preferences'),
  saveSearchPreferences: (value:Pick<SearchPreferences,'target_roles'|'locations'>) => request<SearchPreferences>('/search-preferences',{method:'PUT',body:JSON.stringify(value)}),
  addLinkedInJob: (value:{url:string;application_url?:string;title:string;company:string;location:string;description:string}) => request('/linkedin/jobs',{method:'POST',body:JSON.stringify(value)}),
  fetchManualEmployerJob: (value:{company:'Infosys'|'JPMorgan Chase'|'Deloitte'|'Cognizant'|'Capgemini';url:string}) => request<{parsed:boolean;url:string;company:string;http_status:number|null;reason?:string|null;title?:string;location?:string;description?:string;external_id?:string;missing_fields:string[]}>('/manual/employer-jobs/fetch',{method:'POST',body:JSON.stringify(value)}),
  addManualEmployerJob: (value:{company:'Infosys'|'JPMorgan Chase'|'Deloitte'|'Cognizant'|'Capgemini';url:string;application_url?:string;title:string;location:string;description:string}) => request('/manual/employer-jobs',{method:'POST',body:JSON.stringify(value)}),
  interpretJob: (description:string) => request<{model:string;summary:string;explicit_requirements:string[];ambiguities:string[];candidate_facts_used:boolean}>('/ai/interpret-job',{method:'POST',body:JSON.stringify({description})}),
  aiStatus: () => request<{provider:string;model:string;configured:boolean;requests_remaining:number;reserved_tokens_remaining:number}>('/ai/status'),
  aiConversations: () => request<{items:AIConversation[];count:number}>('/ai/conversations'),
  createAIConversation: () => request<AIConversation>('/ai/conversations',{method:'POST'}),
  aiConversation: (id:number) => request<{conversation:AIConversation;messages:AIMessage[]}>(`/ai/conversations/${id}`),
  sendAIMessage: (id:number,message:string) => request<AIMessage>(`/ai/conversations/${id}/messages`,{method:'POST',body:JSON.stringify({message})}),
  retryAIMessage: (id:number,messageId:number) => request<AIMessage>(`/ai/conversations/${id}/messages`,{method:'POST',body:JSON.stringify({retry_message_id:messageId})}),
  refresh: () => request<{ status:'completed'|'partially_completed'|'failed';source_counts:{success:number;empty:number;failed:number};enabled_sources:number;items: { provider: string; company: string; status: string; jobs_returned: number; error: string | null }[] }>('/discovery/refresh', { method: 'POST' }),
  profile: () => request<{ profile: { id: number; display_name: string }; facts: Record<string, { value: unknown; source: string; verification_status: string; updated_at: string }> }>('/candidate/profile'),
  saveProfile: (profile: CandidateProfile) => request('/candidate/profile', { method: 'PUT', body: JSON.stringify(profile) }),
  candidateKnowledge: () => request<KnowledgeBaseData>('/candidate-knowledge'),
  uploadCareerDocument: async (file:File,category:string,versionOf?:number,primary=false) => {
    const params=new URLSearchParams({filename:file.name,category});
    if(primary) params.set('primary','true');
    if(versionOf) params.set('version_of',String(versionOf));
    const token=sessionStorage.getItem(tokenKey);
    const response=await fetch(`${base}/candidate-knowledge/documents?${params}`,{method:'POST',headers:{'Content-Type':'application/pdf',...(token?{Authorization:`Bearer ${token}`}:{})},body:file});
    const result=await response.json().catch(()=>({}));
    if(!response.ok) throw new Error(result.detail??`Upload failed (${response.status})`);
    return result as {duplicate:boolean;message?:string;document:KnowledgeBaseData['documents'][number];facts?:KnowledgeBaseData['facts']};
  },
  downloadCareerDocument: async (id:number) => {
    const token=sessionStorage.getItem(tokenKey);
    const response=await fetch(`${base}/candidate-knowledge/documents/${id}/content`,{headers:token?{Authorization:`Bearer ${token}`}:{}});
    if(!response.ok){const result=await response.json().catch(()=>({}));throw new Error(result.detail??`Download failed (${response.status})`);}
    return response.blob();
  },
  setPrimaryResume: (id:number) => request(`/candidate-knowledge/documents/${id}/primary`,{method:'PATCH'}),
  deleteCareerDocument: (id:number) => request<{deleted:boolean;associated_extracted_facts_deleted:boolean}>(`/candidate-knowledge/documents/${id}`,{method:'DELETE'}),
  reviewCareerFact: (id:number,status:'verified'|'rejected') => request(`/candidate-knowledge/facts/${id}/review`,{method:'PATCH',body:JSON.stringify({status})}),
  resolveCareerConflict: (id:number,value:{fact_id?:number;correction?:string;resolution_note?:string}) => request(`/candidate-knowledge/conflicts/${id}/resolve`,{method:'POST',body:JSON.stringify(value)}),
  updateCareerPreferences: (preferences:Partial<CareerPreferences>) => request<CareerPreferences>('/candidate-knowledge/preferences',{method:'PUT',body:JSON.stringify(preferences)}),
  applications: (q = '') => request<{ items: Application[]; count: number }>(`/applications?q=${encodeURIComponent(q)}`),
  applicationWorkflows: () => request<{items:ApplicationWorkflow[];count:number}>('/application-workflows'),
  createWorkflow: (value:{job_id?:number;linkedin_job_id?:number;notes?:string}) => request<ApplicationWorkflow & {created:boolean}>('/application-workflows',{method:'POST',body:JSON.stringify(value)}),
  resumeWorkflow: (id:number) => request<{workflow:ApplicationWorkflow}>('/application-workflows/'+id+'/resume',{method:'POST'}),
  prepareMaterials: (id:number,questions:string[]) => request<{workflow:ApplicationWorkflow;application_materials:NonNullable<ApplicationWorkflow['draft_data']>['application_materials']}>('/application-workflows/'+id+'/materials',{method:'POST',body:JSON.stringify({questions})}),
  prepareReferralDraft: (id:number,contact:{name:string;role:string;team:string;location:string;source_url:string;source_evidence:string;confidence:number}) => request<{workflow:ApplicationWorkflow;referral_draft:NonNullable<ApplicationWorkflow['draft_data']>['referral_draft']}>('/application-workflows/'+id+'/referral-draft',{method:'POST',body:JSON.stringify(contact)}),
  updateWorkflow: (id:number,value:{notes:string;follow_up_at:string|null}) => request<ApplicationWorkflow>('/application-workflows/'+id,{method:'PATCH',body:JSON.stringify(value)}),
  workflowStatus: (id:number,value:{status:string;evidence_url?:string;reference?:string}) => request('/application-workflows/'+id+'/status',{method:'PATCH',body:JSON.stringify(value)}),
  workflowDetail: (id:number) => request<{workflow:ApplicationWorkflow;events:{id:number;event_type:string;status:string;detail:string;evidence_url:string|null;occurred_at:string;verification_status:string}[];tasks:{id:number;task_key:string;title:string;description:string;status:string}[]}>('/application-workflows/'+id),
  applicationDetail: (id: number) => request<{ application: Application & { description: string }; events: { id: number; event_type: string; detail: string; created_at: string }[]; answers: unknown[] }>(`/applications/${id}`),
  tasks: () => request<{ items: Task[]; count: number }>('/tasks'),
  resolveTask: (id: number) => request(`/tasks/${id}/resolve`, { method: 'POST' }),
  status: (id: number, status: string, evidenceUrl?: string) => request(`/applications/${id}/status`, { method: 'PATCH', body: JSON.stringify({ status, evidence_url: evidenceUrl }) }),
};

export type AIConversation = {id:number;title:string;created_at:string;updated_at:string;last_message?:string|null};
export type AIMessage = {id:number;role:'user'|'assistant';content:string;created_at:string;model?:string};
