export interface ProjectSummary {
  id: string;
  name: string;
  description: string;
  default_env: string;
  enabled_plugins: string[];
  flow_count: number;
  env_count: number;
  interface_count: number;
  run_count: number;
  script_count?: number;
  updated_at: string;
}

export interface PluginPack {
  id: string;
  name: string;
  description: string;
  locked: boolean;
  enabled: boolean;
  order: number;
  step_prefixes: string[];
  listener_ids?: string[];
  skill_ids?: string[];
  mcp_tool_ids?: string[];
}

export interface PluginSkillMeta {
  name: string;
  description?: string;
  pack_id: string;
  path?: string;
  content?: string;
}

export interface PluginMcpToolMeta {
  name: string;
  description?: string;
  pack_id: string;
  input_schema?: {
    type?: string;
    properties?: Record<string, any>;
    required?: string[];
  };
}

export interface DataFileSummary {
  name: string;
  filename: string;
  dataset_file: string;
  ext: string;
  size: number;
}

export interface DataFilePreview {
  path: string;
  total_rows: number;
  columns: string[];
  sample: Array<Record<string, any>>;
}

export interface StepMeta {
  action: string;
  group: string;
  label: string;
  description?: string;
  color?: string;
  ports?: string[];
  top_ports?: string[];
  params_schema?: {
    type?: string;
    properties?: Record<string, any>;
    required?: string[];
  };
  pack_id: string;
  enabled: boolean;
  hidden_in_palette?: boolean;
}

export interface FlowListItem {
  id: string;
  folder?: string;
  name: string;
  category?: string;
  description?: string;
  node_count?: number;
  edge_count?: number;
  updated_at?: string;
}

export interface FlowDoc {
  default_env?: string;
  id: string;
  name: string;
  project_id?: string;
  description?: string;
  category?: string;
  mode?: "once" | "dataset" | "repeat" | string;
  dataset_file?: string;
  dataset?: Array<Record<string, any>>;
  repeat?: {
    count?: number;
    interval_ms?: number;
  };
  parallel?: boolean;
  max_workers?: number;
  nodes: Array<{
    id: string;
    action: string;
    label?: string;
    params?: Record<string, any>;
    save_as?: string;
    on_error?: string;
    x?: number;
    y?: number;
    flip_x?: boolean;
    flip_y?: boolean;
    start_node?: boolean;
  }>;
  edges: Array<{
    from: string;
    to: string;
    port?: string;
  }>;
  vars?: Record<string, any>;
  resources?: Record<string, any>;
  [key: string]: any;
}

export interface ScriptSummary {
  name: string;
  rel_path?: string;
  filename: string;
  ext?: string;
  language?: string;
  folder?: string;
  autoload: boolean;
  actions: string[];
  syntax_error: string;
  size: number;
  updated_at: string;
}

export interface ScriptDetail extends ScriptSummary {
  content: string;
  load_errors?: Array<{ source: string; error: string }>;
  actions_meta?: StepMeta[];
}

export interface EnvDetail {
  name: string;
  is_local?: boolean;
  description: string;
  vars: Record<string, any>;
  resources: Record<string, any>;
  secret_keys?: string[];
}

export interface InterfaceEndpoint {
  method: string;
  path: string;
  summary?: string;
  tags?: string[];
  headers?: string[];
  has_body?: boolean;
  body?: any;
}

export interface InterfaceCollection {
  name: string;
  filename: string;
  kind: string;
  protocol?: string;
  env?: string;
  title: string;
  count: number;
  source?: string;
  endpoints: InterfaceEndpoint[];
}

export interface InterfaceSummary {
  name: string;
  filename: string;
  kind: string;
  protocol?: string;
  env?: string;
  title?: string;
  count: number;
  source?: string;
}

export interface InterfaceItem {
  alias?: string;
  name?: string;
  category?: string;
  section?: string;
  component?: string;
  attr?: string;
  type?: string;
  default?: any;
  note?: string;
  [key: string]: any;
}

export interface InterfaceDetail {
  name: string;
  source?: string;
  filename?: string;
  kind: string;
  protocol?: string;
  env?: string;
  title?: string;
  endpoints?: InterfaceEndpoint[];
  items?: InterfaceItem[];
}

export interface HarnessSessionSummary {
  session_id: string;
  id: string;
  title: string;
  preview?: string;
  messages_count: number;
  turns: number;
  flow_id?: string;
  parent_session_id?: string;
  role_label?: string;
  env_override?: string;
  vars_override?: Record<string, any>;
  has_flow_override?: boolean;
  flow_override?: Record<string, any> | null;
  usage?: Record<string, any>;
  updated_at?: string;
  mtime?: number;
}

export interface HarnessSessionDetail extends HarnessSessionSummary {
  system: Array<Record<string, any> | string>;
  messages: Array<Record<string, any>>;
  artifacts?: Record<string, any>;
  capabilities?: Record<string, any>;
  context?: Record<string, any>;
}

export interface ProjectTree {
  project_id: string;
  flows: FlowListItem[];
  flow_folders: string[];
  scripts: ScriptSummary[];
  script_folders?: string[];
  environments: Array<{ name: string; description?: string }>;
  interfaces?: InterfaceCollection[];
  harness_sessions?: HarnessSessionSummary[];
}

export interface RunSummaryItem {
  run_id: string;
  status_class: string;
  category?: string;
  manifest?: {
    plan_id?: string;
    plan_name?: string;
    started_at?: string;
  };
  summary?: {
    ok?: boolean;
    exec_status?: string;
    total?: number;
    ok_count?: number;
    error_count?: number;
    duration_ms?: number;
  };
}

export interface LiveRunOutput {
  flow_id: string;
  flow_name: string;
  ok: boolean;
  exec_status?: string;
  duration_ms?: number;
  finished_at: string;
  error?: string;
  steps: Array<{
    step_no?: number;
    id?: string;
    action?: string;
    label?: string;
    branch?: string;
    ok?: boolean;
    duration_ms?: number;
    error?: string;
    output?: any;
  }>;
}

function encodePath(path: string): string {
  return path
    .split("/")
    .filter(Boolean)
    .map(encodeURIComponent)
    .join("/");
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const isFormData = typeof FormData !== "undefined" && init?.body instanceof FormData;
  const res = await fetch(url, {
    ...init,
    headers: isFormData
      ? (init?.headers || {})
      : { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      msg = data.detail || data.error || msg;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return res.json();
}

export const api = {
  listProjects: () => req<ProjectSummary[]>("/api/projects"),
  saveProject: (data: Partial<ProjectSummary> & { id: string }) =>
    req<ProjectSummary>("/api/projects", { method: "PUT", body: JSON.stringify(data) }),
  getProjectTree: (pid: string) =>
    req<ProjectTree>(`/api/projects/${encodeURIComponent(pid)}/tree`),
  listHarnessSessions: (pid: string) =>
    req<HarnessSessionSummary[]>(`/api/projects/${encodeURIComponent(pid)}/harness/sessions`),
  getHarnessSession: (pid: string, sessionId: string) =>
    req<HarnessSessionDetail>(
      `/api/projects/${encodeURIComponent(pid)}/harness/sessions/${encodeURIComponent(sessionId)}`
    ),
  renameHarnessSession: (pid: string, sessionId: string, newId: string) =>
    req<{ ok: boolean; old_id: string; new_id: string }>(
      `/api/projects/${encodeURIComponent(pid)}/harness/sessions/${encodeURIComponent(sessionId)}`,
      { method: "PUT", body: JSON.stringify({ new_id: newId }) }
    ),
  deleteHarnessSession: (pid: string, sessionId: string, cascade = true) =>
    req<{ ok: boolean; session_id: string }>(
      `/api/projects/${encodeURIComponent(pid)}/harness/sessions/${encodeURIComponent(sessionId)}${cascade ? "?cascade=true" : ""}`,
      { method: "DELETE" }
    ),
  updateHarnessSessionOverrides: (
    pid: string,
    sessionId: string,
    payload: {
      env_override?: string | null;
      vars_override?: Record<string, any> | null;
      flow_override?: Record<string, any> | null;
    }
  ) =>
    req<{
      ok: boolean;
      session_id: string;
      env_override: string;
      vars_override: Record<string, any>;
      has_flow_override?: boolean;
      flow_override?: Record<string, any> | null;
    }>(
      `/api/projects/${encodeURIComponent(pid)}/harness/sessions/${encodeURIComponent(sessionId)}`,
      { method: "PATCH", body: JSON.stringify(payload) }
    ),
  renameItem: (pid: string, kind: "flow" | "script" | "env", oldId: string, newId: string) =>
    req<{ ok: boolean; kind: string; old_id: string; new_id: string }>(
      `/api/projects/${encodeURIComponent(pid)}/rename`,
      { method: "POST", body: JSON.stringify({ kind, old_id: oldId, new_id: newId }) }
    ),
  createFlowFolder: (pid: string, path: string) =>
    req<{ ok: boolean; path: string }>(`/api/projects/${encodeURIComponent(pid)}/folders`, {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  createScriptFolder: (pid: string, path: string) =>
    req<{ ok: boolean; path: string }>(`/api/projects/${encodeURIComponent(pid)}/script-folders`, {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  deleteFlowFolder: (pid: string, path: string) =>
    req<{ ok: boolean; path: string }>(
      `/api/projects/${encodeURIComponent(pid)}/folders?path=${encodeURIComponent(path)}`,
      { method: "DELETE" }
    ),
  deleteScriptFolder: (pid: string, path: string) =>
    req<{ ok: boolean; path: string }>(
      `/api/projects/${encodeURIComponent(pid)}/script-folders?path=${encodeURIComponent(path)}`,
      { method: "DELETE" }
    ),
  listEnvs: (pid: string) =>
    req<Array<{ name: string; description?: string }>>(`/api/projects/${encodeURIComponent(pid)}/environments`),
  getEnv: (pid: string, name: string, reveal = false) =>
    req<EnvDetail>(`/api/projects/${encodeURIComponent(pid)}/environments/${encodeURIComponent(name)}?reveal=${reveal ? "true" : "false"}`),
  saveEnv: (pid: string, name: string, payload: { description?: string; vars?: Record<string, any>; resources?: Record<string, any> }) =>
    req<EnvDetail>(`/api/projects/${encodeURIComponent(pid)}/environments/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  deleteEnv: (pid: string, name: string) =>
    req<{ ok: boolean }>(`/api/projects/${encodeURIComponent(pid)}/environments/${encodeURIComponent(name)}`, {
      method: "DELETE",
    }),
  getFlowMeta: (pid: string) =>
    req<{ atoms: StepMeta[]; packs: PluginPack[]; port_labels: Record<string, string> }>(
      `/api/flow/meta?project_id=${encodeURIComponent(pid)}`
    ),
  listFlows: (pid: string) =>
    req<FlowListItem[]>(`/api/flow/list?project_id=${encodeURIComponent(pid)}`),
  getFlow: (pid: string, fid: string) =>
    req<FlowDoc>(`/api/flow/items/${encodePath(fid)}?project_id=${encodeURIComponent(pid)}`),
  saveFlow: (pid: string, doc: FlowDoc) =>
    req<FlowDoc>(`/api/flow/items?project_id=${encodeURIComponent(pid)}`, {
      method: "PUT",
      body: JSON.stringify(doc),
    }),
  deleteFlow: (pid: string, fid: string) =>
    req<{ ok: boolean }>(`/api/flow/items/${encodePath(fid)}?project_id=${encodeURIComponent(pid)}`, {
      method: "DELETE",
    }),
  validatePlan: (pid: string, plan: FlowDoc, env: string) =>
    req<{ ok: boolean; errors: string[]; warnings: string[] }>("/api/plans/validate", {
      method: "POST",
      body: JSON.stringify({ plan, project_id: pid, env }),
    }),
  startJob: (pid: string, plan: FlowDoc, env: string) =>
    req<{ job_id: string }>("/api/jobs", {
      method: "POST",
      body: JSON.stringify({ plan, project_id: pid, env }),
    }),
  getJob: (jobId: string, eventsFrom?: number) =>
    req<any>(
      `/api/jobs/${encodeURIComponent(jobId)}${typeof eventsFrom === "number" && eventsFrom >= 0 ? `?events_from=${eventsFrom}` : ""}`
    ),
  cancelJob: (jobId: string) =>
    req<{ ok: boolean }>(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }),
  submitJobInput: (
    jobId: string,
    payload: { prompt_id?: string; action: "confirm" | "reject"; choice?: any; comment?: string }
  ) =>
    req<{ ok: boolean; job_id: string }>(`/api/jobs/${encodeURIComponent(jobId)}/input`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  listRuns: (pid: string) => req<RunSummaryItem[]>(`/api/runs?project_id=${encodeURIComponent(pid)}`),
  getRun: (pid: string, runId: string) =>
    req<any>(`/api/runs/${encodeURIComponent(runId)}?project_id=${encodeURIComponent(pid)}`),
  listScripts: (pid: string) =>
    req<ScriptSummary[]>(`/api/projects/${encodeURIComponent(pid)}/scripts`),
  getScript: (pid: string, name: string) =>
    req<ScriptDetail>(`/api/projects/${encodeURIComponent(pid)}/scripts/${encodePath(name)}`),
  saveScript: (pid: string, name: string, content: string, validateSyntax = true) =>
    req<ScriptDetail>(`/api/projects/${encodeURIComponent(pid)}/scripts/${encodePath(name)}`, {
      method: "PUT",
      body: JSON.stringify({ content, validate_syntax: validateSyntax }),
    }),
  getPluginDirs: () =>
    req<{ dirs: string[]; load_errors: Array<{ source: string; error: string }> }>("/api/plugins/dirs"),
  savePluginDirs: (dirs: string[]) =>
    req<{
      ok: boolean;
      dirs: string[];
      packs_count: number;
      steps_count: number;
      load_errors: Array<{ source: string; error: string }>;
    }>("/api/plugins/dirs", { method: "PUT", body: JSON.stringify({ dirs }) }),
  reloadPlugins: () =>
    req<{
      ok: boolean;
      dirs: string[];
      packs_count: number;
      steps_count: number;
      load_errors: Array<{ source: string; error: string }>;
    }>("/api/plugins/reload", { method: "POST" }),
  listPluginSkills: (pid = "", includeCore = false) => {
    const qs: string[] = [];
    if (pid) qs.push(`project_id=${encodeURIComponent(pid)}`);
    if (includeCore) qs.push("include_core=true");
    return req<{ skills: PluginSkillMeta[]; mcp_tools: PluginMcpToolMeta[] }>(
      `/api/plugins/skills${qs.length ? `?${qs.join("&")}` : ""}`
    );
  },
  getPluginSkill: (skillName: string, pid = "") =>
    req<PluginSkillMeta>(
      `/api/plugins/skills/${encodeURIComponent(skillName)}${pid ? `?project_id=${encodeURIComponent(pid)}` : ""}`
    ),
  listDataFiles: (pid: string) =>
    req<DataFileSummary[]>(`/api/projects/${encodeURIComponent(pid)}/data-files`),
  previewDataFile: (pid: string, path: string) =>
    req<DataFilePreview>(
      `/api/projects/${encodeURIComponent(pid)}/data-files/preview?path=${encodeURIComponent(path)}`
    ),
  deleteScript: (pid: string, name: string) =>
    req<{ ok: boolean }>(`/api/projects/${encodeURIComponent(pid)}/scripts/${encodePath(name)}`, {
      method: "DELETE",
    }),
  listInterfaces: (pid: string) =>
    req<InterfaceSummary[]>(`/api/projects/${encodeURIComponent(pid)}/interfaces`),
  getInterface: (pid: string, name: string, source = "root") =>
    req<InterfaceDetail>(
      `/api/projects/${encodeURIComponent(pid)}/interfaces/${encodeURIComponent(name)}?source=${encodeURIComponent(source)}`
    ),
  saveInterface: (pid: string, name: string, source: string, data: Partial<InterfaceDetail>) =>
    req<InterfaceDetail>(
      `/api/projects/${encodeURIComponent(pid)}/interfaces/${encodeURIComponent(name)}?source=${encodeURIComponent(source)}`,
      { method: "PUT", body: JSON.stringify(data) }
    ),
  deleteInterface: (pid: string, name: string, source = "root") =>
    req<{ ok: boolean }>(
      `/api/projects/${encodeURIComponent(pid)}/interfaces/${encodeURIComponent(name)}?source=${encodeURIComponent(source)}`,
      { method: "DELETE" }
    ),
  importInterface: (pid: string, file: File, env = "") =>
    req<{ ok: boolean; name: string; filename: string; env?: string }>(
      `/api/projects/${encodeURIComponent(pid)}/interfaces/import${env ? `?env=${encodeURIComponent(env)}` : ""}`,
      { method: "POST", body: (() => { const fd = new FormData(); fd.append("file", file); return fd; })() }
    ),
};
