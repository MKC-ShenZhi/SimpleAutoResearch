import type {
  CreationPreview,
  DeliverySnapshot,
  FigureAnnotationItem,
  FigureBundle,
  FileEntry,
  HostProbeResult,
  HostsResponse,
  HostTelemetry,
  MetaResponse,
  ModelProfileSummary,
  ModelSettingsResponse,
  TaskListItem,
  TaskSnapshot,
} from './types';

function readToken(): string {
  const hash = window.location.hash.replace(/^#/, '');
  if (hash) {
    sessionStorage.setItem('sar_token', hash);
    return hash;
  }
  return sessionStorage.getItem('sar_token') || '';
}

const TOKEN = readToken();

function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  return {
    Authorization: `Bearer ${TOKEN}`,
    ...extra,
  };
}

async function apiGet<T>(path: string): Promise<T> {
  const res = await fetch(path, { headers: authHeaders() });
  if (!res.ok) {
    let msg = `请求失败 (${res.status})`;
    try {
      const body = await res.json();
      if (body?.error) msg = body.error;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

async function apiPost<T>(payload: Record<string, unknown>): Promise<T> {
  const res = await fetch('/api/action', {
    method: 'POST',
    headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(body?.error || `操作失败 (${res.status})`);
  }
  return body as T;
}

export const api = {
  getMeta: () => apiGet<MetaResponse>('/api/meta'),
  getTasks: () => apiGet<TaskListItem[]>('/api/tasks?meta=1'),
  getTask: (task: string) => apiGet<TaskSnapshot>(`/api/task?task=${encodeURIComponent(task)}`),
  getDelivery: (task: string) => apiGet<DeliverySnapshot>(`/api/delivery?task=${encodeURIComponent(task)}`),
  getFigures: (task: string) => apiGet<FigureBundle[]>(`/api/figures?task=${encodeURIComponent(task)}`),
  async fetchFigureRevisionBlob(task: string, figure: string, version: number): Promise<{ blob: Blob; contentType: string }> {
    const url = `/api/figure-revision?task=${encodeURIComponent(task)}&figure=${encodeURIComponent(figure)}&version=${version}`;
    const res = await fetch(url, { headers: authHeaders() });
    if (!res.ok) throw new Error('无法读取该历史版本图表');
    return {
      blob: await res.blob(),
      contentType: res.headers.get('Content-Type') || 'image/png',
    };
  },
  reviseFigure: (
    task: string,
    figure: string,
    items: FigureAnnotationItem[],
    generatorScript?: string | null
  ) =>
    apiPost<{ task: string; message: string }>({
      op: 'revise_figure',
      task,
      figure,
      generator_script: generatorScript || undefined,
      items: items.map(({ note, x, y, w, h }) => ({
        note,
        ...(x !== undefined && y !== undefined && w !== undefined && h !== undefined ? { x, y, w, h } : {}),
      })),
    }),
  getFiles: (task: string, mount: string, path = '') =>
    apiGet<FileEntry[]>(
      `/api/files?task=${encodeURIComponent(task)}&mount=${encodeURIComponent(mount)}&path=${encodeURIComponent(path)}`
    ),
  getModelSettings: () => apiGet<ModelSettingsResponse>('/api/model-settings'),
  getHosts: () => apiGet<HostsResponse>('/api/hosts'),
  probeHost: (host: string) => apiGet<HostProbeResult>(`/api/hosts/probe?host=${encodeURIComponent(host)}`),
  getHostTelemetry: (host: string) =>
    apiGet<HostTelemetry>(`/api/hosts/telemetry?host=${encodeURIComponent(host)}`),

  async fetchFileBlob(task: string, mount: string, path: string): Promise<{ blob: Blob; contentType: string }> {
    const url = `/api/file?task=${encodeURIComponent(task)}&mount=${encodeURIComponent(mount)}&path=${encodeURIComponent(path)}`;
    const res = await fetch(url, { headers: authHeaders() });
    if (!res.ok) {
      throw new Error('无法读取该文件');
    }
    return {
      blob: await res.blob(),
      contentType: res.headers.get('Content-Type') || 'application/octet-stream',
    };
  },

  async fetchPdfPage(task: string, mount: string, path: string, page: number): Promise<{ url: string; totalPages: number }> {
    const url = `/api/pdf-page?task=${encodeURIComponent(task)}&mount=${encodeURIComponent(mount)}&path=${encodeURIComponent(path)}&page=${page}`;
    const res = await fetch(url, { headers: authHeaders() });
    if (!res.ok) {
      throw new Error('分页图片渲染不可用（缺少 Poppler）；请切换回原生阅读器或用系统默认应用打开');
    }
    const totalPages = parseInt(res.headers.get('X-PDF-Pages') || '1', 10) || 1;
    const blob = await res.blob();
    return { url: URL.createObjectURL(blob), totalPages };
  },

  revealFile: (task: string, mount: string, path: string) =>
    apiPost<{ task: string; path: string; message: string }>({
      op: 'reveal_file',
      task,
      mount,
      path,
    }),

  openFileExternal: (task: string, mount: string, path: string) =>
    apiPost<{ task: string; path: string; message: string }>({
      op: 'open_file_external',
      task,
      mount,
      path,
    }),

  resolveFilePath: (task: string, mount: string, path: string) =>
    apiPost<{ task: string; path: string }>({
      op: 'resolve_file_path',
      task,
      mount,
      path,
    }),

  previewCreate: (payload: Record<string, unknown>) =>
    apiPost<CreationPreview>({ op: 'preview_create', ...payload }),

  createTask: (payload: Record<string, unknown>) =>
    apiPost<{ task: string }>({ op: 'create', confirmed: true, ...payload }),

  sendFeedback: (task: string, feedback: string, independentReview: boolean) =>
    apiPost<{ task: string; message: string }>({
      op: 'feedback',
      task,
      submission_id: crypto.randomUUID(),
      feedback,
      independent_review_required: independentReview,
    }),

  stopTask: (task: string) => apiPost<{ message: string }>({ op: 'stop', task }),
  reconcileInterruptedProcess: (task: string, autoResume = true) =>
    apiPost<{ task: string; reconciled: string[]; auto_resume: boolean; message: string }>({
      op: 'reconcile_interrupted_process',
      task,
      auto_resume: autoResume,
    }),
  resumeTask: (task: string, autoApprove?: boolean) =>
    apiPost<{ task: string; message: string }>({
      op: 'resume',
      task,
      ...(autoApprove !== undefined ? { auto_approve: autoApprove } : {}),
    }),

  grantAccess: (
    task: string,
    grants: { allow_execution?: boolean; allow_network?: boolean; allow_vision?: boolean; auto_approve?: boolean }
  ) =>
    apiPost<{ task: string; granted: string[] }>({
      op: 'grant_access',
      task,
      supply_id: crypto.randomUUID(),
      ...grants,
    }),

  authorizeRemaining: (
    task: string,
    allowances: {
      llm_requests?: number;
      total_tokens?: number;
      process_invocations?: number;
      process_wall_seconds?: number;
    },
    autoResume = true,
    reason?: string
  ) =>
    apiPost<{ task: string; authorized: Record<string, number>; auto_resume?: boolean; message: string }>({
      op: 'authorize_remaining',
      task,
      authorization_id: crypto.randomUUID(),
      allowances,
      auto_resume: autoResume,
      reason: reason || (autoResume ? '用户在桌面工作台追加额度并继续任务' : '用户在桌面工作台仅追加剩余额度'),
    }),

  setAutoApprove: (task: string, autoApprove: boolean) =>
    apiPost<{ task: string; auto_approve: boolean }>({
      op: 'set_auto_approve',
      task,
      auto_approve: autoApprove,
    }),

  archiveTask: (task: string) =>
    apiPost<{ task: string; archived_to: string }>({
      op: 'archive_task',
      task,
    }),

  deleteTask: (task: string) =>
    apiPost<{ task: string; deleted: boolean }>({
      op: 'delete_task',
      task,
      confirmed: true,
    }),

  renameTask: (task: string, title: string) =>
    apiPost<{ task: string; display_title: string | null }>({
      op: 'rename_task',
      task,
      title,
    }),

  saveModelRoutes: (catalogSha256: string, routes: Record<string, string>) =>
    apiPost<{ settings: ModelSettingsResponse; profiles: ModelProfileSummary[] }>({
      op: 'save_model_routes',
      catalog_sha256: catalogSha256,
      routes,
    }),

  approveExecution: (task: string, token: string, remember: boolean) =>
    apiPost<{ task: string; message: string }>({
      op: 'approve',
      task,
      token,
      remember_execution: remember,
    }),

  rejectExecution: (task: string, token: string, reason: string) =>
    apiPost<{ task: string; message: string }>({
      op: 'reject',
      task,
      token,
      reason: reason || '用户拒绝执行该命令',
    }),

  switchModel: (task: string, model: string, bindingId: string, reason: string) =>
    apiPost<{ task: string }>({
      op: 'switch',
      task,
      model,
      binding_id: bindingId,
      switch_id: crypto.randomUUID(),
      reason: reason || '用户在桌面工作台切换模型',
      confirmed: true,
    }),

  saveModelProfile: (payload: {
    catalog_sha256: string;
    name: string;
    base_url: string;
    model: string;
    api_key_env: string;
    api_key: string;
    default: boolean;
  }) =>
    apiPost<{ settings: ModelSettingsResponse; profiles: ModelProfileSummary[] }>({
      op: 'save_model_profile',
      ...payload,
    }),

  deleteModelProfile: (catalogSha256: string, name: string) =>
    apiPost<{ settings: ModelSettingsResponse; profiles: ModelProfileSummary[] }>({
      op: 'delete_model_profile',
      catalog_sha256: catalogSha256,
      name,
    }),

  saveHost: (payload: {
    host_id: string;
    host: string;
    port: number;
    user: string;
    remote_root: string;
    python: string;
    identity_file: string;
    password_env: string;
    password: string;
    max_pull_file_mb: number;
  }) =>
    apiPost<HostsResponse>({
      op: 'save_host',
      ...payload,
    }),

  deleteHost: (hostId: string) =>
    apiPost<HostsResponse>({
      op: 'delete_host',
      host_id: hostId,
    }),

  setModelsConfigPath: (path: string) =>
    apiPost<{ settings: ModelSettingsResponse; profiles: ModelProfileSummary[] }>({
      op: 'set_models_config_path',
      path,
    }),
};

export const desktopBridge = {
  isNative: () => Boolean(window.pywebview?.api),
  async pickFiles(): Promise<string[]> {
    if (window.pywebview?.api?.pick_files) {
      return (await window.pywebview.api.pick_files()) || [];
    }
    return [];
  },
  async pickFolder(): Promise<string[]> {
    if (window.pywebview?.api?.pick_folder) {
      return (await window.pywebview.api.pick_folder()) || [];
    }
    return [];
  },
};
