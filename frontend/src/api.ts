import type { Application, ApplicationWorkflow, CandidateProfile, CareerPreferences, Employer, EmployerCredential, ExtractionSummary, Job, KnowledgeBaseData, KnowledgeFact, LocalDevice, LocalPairingCode, SearchPreferences, Summary, Task, Source } from './types';

const base = (import.meta.env.VITE_API_BASE as string | undefined) ?? 'http://localhost:8000/api';
const tokenKey = 'careerops-session';

export class AuthRequiredError extends Error {}

export function formatApiError(detail: unknown, status: number): string {
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const parts = detail.map(item => {
      if (typeof item === 'string') return item;
      if (item && typeof item === 'object') {
        const rec = item as { loc?: unknown[]; msg?: unknown };
        const loc = Array.isArray(rec.loc)
          ? rec.loc.filter(p => p !== 'body').map(String).join('.')
          : '';
        const msg = typeof rec.msg === 'string' ? rec.msg : 'Invalid value';
        return loc ? `${loc}: ${msg}` : msg;
      }
      return String(item);
    }).filter(Boolean);
    if (parts.length) return parts.join('; ');
  }
  if (detail && typeof detail === 'object') {
    const rec = detail as { message?: unknown; detail?: unknown };
    if (typeof rec.message === 'string' && rec.message.trim()) return rec.message;
    if (typeof rec.detail === 'string' && rec.detail.trim()) return rec.detail;
  }
  return `Request failed (${status})`;
}

async function request<T>(path: string, options?: RequestInit, unauthenticated = false): Promise<T> {
  const token = sessionStorage.getItem(tokenKey);
  const response = await fetch(`${base}${path}`, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(token && !unauthenticated ? { Authorization: `Bearer ${token}` } : {}), ...options?.headers },
  });
  if (response.status === 401 && path !== '/auth/login') throw new AuthRequiredError('Sign in to access your private CareerOps workspace.');
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(formatApiError(body?.detail, response.status));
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
    if(!response.ok) throw new Error(formatApiError(result?.detail, response.status));
    return result as {duplicate:boolean;message?:string;document:KnowledgeBaseData['documents'][number];facts?:KnowledgeBaseData['facts'];summary?:ExtractionSummary};
  },
  downloadCareerDocument: async (id:number) => {
    const token=sessionStorage.getItem(tokenKey);
    const response=await fetch(`${base}/candidate-knowledge/documents/${id}/content`,{headers:token?{Authorization:`Bearer ${token}`}:{}});
    if(!response.ok){const result=await response.json().catch(()=>({}));throw new Error(formatApiError(result?.detail, response.status));}
    return response.blob();
  },
  autofillProfileFromKnowledge: () => request<{updated_fields:string[]}>('/candidate-knowledge/autofill-profile',{method:'POST'}),
  setPrimaryResume: (id:number) => request(`/candidate-knowledge/documents/${id}/primary`,{method:'PATCH'}),
  verifyCareerDocument: (id:number) => request<{document_id:number;original_filename:string;retrievable:boolean;checksum_match:boolean;stored_checksum:string;computed_checksum:string;file_size:number;verified_at:string}>(`/candidate-knowledge/documents/${id}/verify`,{method:'POST'}),
  reprocessCareerDocument: (id:number) => request<{document:KnowledgeBaseData['documents'][number];summary:ExtractionSummary}>(`/candidate-knowledge/documents/${id}/reprocess`,{method:'POST'}),
  deleteCareerDocument: (id:number) => request<{deleted:boolean;associated_extracted_facts_deleted:boolean}>(`/candidate-knowledge/documents/${id}`,{method:'DELETE'}),
  reviewCareerFact: (id:number,status:'verified'|'rejected',correction?:string) => request(`/candidate-knowledge/facts/${id}/review`,{method:'PATCH',body:JSON.stringify({status,...(correction?{correction}:{})})}),
  bulkReviewCareerFacts: (payload:{action:'accept_high_confidence'|'verify'|'reject';fact_ids?:number[];edits?:{fact_id:number;correction:string}[]}) => request<{updated_count:number;updated_profile_fields:string[];overview:KnowledgeBaseData['overview'];facts:KnowledgeFact[]}>('/candidate-knowledge/facts/bulk-review',{method:'POST',body:JSON.stringify(payload)}),
  resolveCareerConflict: (id:number,value:{fact_id?:number;correction?:string;resolution_note?:string}) => request(`/candidate-knowledge/conflicts/${id}/resolve`,{method:'POST',body:JSON.stringify(value)}),
  updateCareerPreferences: (preferences:Partial<Omit<CareerPreferences,'updated_at'>>) => request<CareerPreferences>('/candidate-knowledge/preferences',{method:'PUT',body:JSON.stringify(preferences)}),
  applications: (q = '') => request<{ items: Application[]; count: number }>(`/applications?q=${encodeURIComponent(q)}`),
  applicationWorkflows: () => request<{items:ApplicationWorkflow[];count:number}>('/application-workflows'),
  createWorkflow: (value:{job_id?:number;linkedin_job_id?:number;notes?:string}) => request<ApplicationWorkflow & {created:boolean}>('/application-workflows',{method:'POST',body:JSON.stringify(value)}),
  resumeWorkflow: (id:number) => request<{workflow:ApplicationWorkflow}>('/application-workflows/'+id+'/resume',{method:'POST'}),
  prepareMaterials: (id:number,questions:string[]) => request<{workflow:ApplicationWorkflow;application_materials:NonNullable<ApplicationWorkflow['draft_data']>['application_materials']}>('/application-workflows/'+id+'/materials',{method:'POST',body:JSON.stringify({questions})}),
  preparePortalPrefill: (id:number) => request<{workflow:ApplicationWorkflow;portal_prefill:NonNullable<ApplicationWorkflow['draft_data']>['portal_prefill']}>('/application-workflows/'+id+'/portal-prefill',{method:'POST'}),
  runBrowserApply: (id:number,autoSubmit=false) => request<{workflow:ApplicationWorkflow;browser_execution:NonNullable<ApplicationWorkflow['draft_data']>['browser_execution']}>('/application-workflows/'+id+'/browser-apply',{method:'POST',body:JSON.stringify({auto_submit:autoSubmit})}),
  startBrowserSession: (id:number) => request<{workflow:ApplicationWorkflow;browser_execution:NonNullable<ApplicationWorkflow['draft_data']>['browser_execution']}>('/application-workflows/'+id+'/browser-start',{method:'POST',body:JSON.stringify({})}),
  resumeBrowserSession: (id:number) => request<{workflow:ApplicationWorkflow;browser_execution:NonNullable<ApplicationWorkflow['draft_data']>['browser_execution']}>('/application-workflows/'+id+'/browser-resume',{method:'POST',body:JSON.stringify({})}),
  submitBrowserSession: (id:number) => request<{workflow:ApplicationWorkflow;browser_execution:NonNullable<ApplicationWorkflow['draft_data']>['browser_execution']}>('/application-workflows/'+id+'/browser-submit',{method:'POST',body:JSON.stringify({confirm_submit:true})}),
  approvePortalPrefill: (id:number) => request<{workflow:ApplicationWorkflow;portal_prefill:NonNullable<ApplicationWorkflow['draft_data']>['portal_prefill']}>('/application-workflows/'+id+'/portal-approve',{method:'POST'}),
  prepareReferralDraft: (id:number,contact:{name:string;role:string;team:string;location:string;source_url:string;source_evidence:string;confidence:number}) => request<{workflow:ApplicationWorkflow;referral_draft:NonNullable<ApplicationWorkflow['draft_data']>['referral_draft']}>('/application-workflows/'+id+'/referral-draft',{method:'POST',body:JSON.stringify(contact)}),
  updateWorkflow: (id:number,value:{notes:string;follow_up_at:string|null}) => request<ApplicationWorkflow>('/application-workflows/'+id,{method:'PATCH',body:JSON.stringify(value)}),
  workflowStatus: (id:number,value:{status:string;evidence_url?:string;reference?:string}) => request('/application-workflows/'+id+'/status',{method:'PATCH',body:JSON.stringify(value)}),
  workflowDetail: (id:number) => request<{workflow:ApplicationWorkflow;events:{id:number;event_type:string;status:string;detail:string;evidence_url:string|null;occurred_at:string;verification_status:string}[];tasks:{id:number;task_key:string;title:string;description:string;status:string}[]}>('/application-workflows/'+id),
  applicationDetail: (id: number) => request<{ application: Application & { description: string }; events: { id: number; event_type: string; detail: string; created_at: string }[]; answers: unknown[] }>(`/applications/${id}`),
  tasks: () => request<{ items: Task[]; count: number }>('/tasks'),
  resolveTask: (id: number) => request(`/tasks/${id}/resolve`, { method: 'POST' }),
  status: (id: number, status: string, evidenceUrl?: string) => request(`/applications/${id}/status`, { method: 'PATCH', body: JSON.stringify({ status, evidence_url: evidenceUrl }) }),
  credentials: () => request<{ items: EmployerCredential[]; count: number }>('/credentials'),
  saveCredential: (value: { employer: string; domain: string; username: string; password: string; enabled?: boolean }) => request<{ item: EmployerCredential }>('/credentials', { method: 'POST', body: JSON.stringify(value) }),
  saveSealedCredential: (value: { device_id: number; action: 'upsert' | 'update'; domain: string; nonce: string; expires_at: string; key_fingerprint: string; ciphertext_b64: string }) => request<{ item: EmployerCredential }>('/credentials/sealed', { method: 'POST', body: JSON.stringify(value) }),
  updateCredential: (id: string, value: { enabled?: boolean; username?: string; password?: string }) => request<{ item: EmployerCredential }>(`/credentials/${id}`, { method: 'PATCH', body: JSON.stringify(value) }),
  deleteCredential: (id: string) => request<{ deleted: boolean }>(`/credentials/${id}`, { method: 'DELETE' }),
  localDevices: () => request<{ items: LocalDevice[]; count: number }>('/local-agent/devices'),
  pairLocalDevice: (device_name: string) => request<LocalPairingCode>('/local-agent/pair', { method: 'POST', body: JSON.stringify({ device_name }) }),
  rotateLocalDevice: (id: number) => request<{ device_id: number; device_token: string }>(`/local-agent/devices/${id}/rotate`, { method: 'POST' }),
  revokeLocalDevice: (id: number) => request<{ revoked: boolean; device_id: number }>(`/local-agent/devices/${id}/revoke`, { method: 'POST' }),
};

export type AIConversation = {id:number;title:string;created_at:string;updated_at:string;last_message?:string|null};
export type AIMessage = {id:number;role:'user'|'assistant';content:string;created_at:string;model?:string};
