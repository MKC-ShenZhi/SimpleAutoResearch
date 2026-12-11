import { useEffect, useState } from 'react';
import {
  CheckCircle2,
  Cpu,
  KeyRound,
  Loader2,
  Plus,
  RefreshCw,
  Save,
  Server,
  ShieldCheck,
  Trash2,
} from 'lucide-react';
import { api } from '../api';
import type { ModelSettingsProfile, ModelSettingsResponse } from '../types';
import { HostsSettingsTab } from './HostsSettingsTab';

interface SettingsViewProps {
  onUpdated: () => Promise<void>;
  onNotify: (msg: string, tone?: 'info' | 'error') => void;
}

export function SettingsView({ onUpdated, onNotify }: SettingsViewProps) {
  const [activeTab, setActiveTab] = useState<'models' | 'hosts'>('models');
  const [settings, setSettings] = useState<ModelSettingsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [configPathDraft, setConfigPathDraft] = useState('');
  const [switchingPath, setSwitchingPath] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);

  const [selectedName, setSelectedName] = useState<string>('__new__');
  const [name, setName] = useState('');
  const [baseUrl, setBaseUrl] = useState('');
  const [model, setModel] = useState('');
  const [apiKeyEnv, setApiKeyEnv] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [isDefault, setIsDefault] = useState(false);
  const [routeDraft, setRouteDraft] = useState<Record<string, string>>({});
  const [savingRoutes, setSavingRoutes] = useState(false);

  const loadForm = (profile: ModelSettingsProfile | null) => {
    if (!profile) {
      setSelectedName('__new__');
      setName('');
      setBaseUrl('');
      setModel('');
      setApiKeyEnv('');
      setApiKey('');
      setIsDefault(false);
      return;
    }
    setSelectedName(profile.name);
    setName(profile.name);
    setBaseUrl(profile.base_url);
    setModel(profile.model);
    setApiKeyEnv(profile.api_key_env);
    setApiKey('');
    setIsDefault(profile.is_default);
  };

  const fetchSettings = async () => {
    try {
      setLoading(true);
      const data = await api.getModelSettings();
      setSettings(data);
      setConfigPathDraft(data.path);
      setRouteDraft({
        text: data.routes?.text || data.default_text || '',
        vision: data.routes?.vision || '',
        review: data.routes?.review || '',
        writing: data.routes?.writing || '',
        code: data.routes?.code || '',
        image: data.routes?.image || '',
      });
      if (data.profiles.length > 0) {
        const target =
          data.profiles.find((p) => p.name === selectedName) ||
          data.profiles.find((p) => p.is_default) ||
          data.profiles[0];
        loadForm(target);
      } else {
        loadForm(null);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '读取模型设置失败', 'error');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void fetchSettings();
  }, []);

  const currentProfile = settings?.profiles.find((p) => p.name === selectedName) || null;

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!settings) return;
    try {
      setSaving(true);
      const res = await api.saveModelProfile({
        catalog_sha256: settings.catalog_sha256,
        name: name.trim(),
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key_env: apiKeyEnv.trim(),
        api_key: apiKey.trim(),
        default: isDefault,
      });
      setSettings(res.settings);
      const saved = res.settings.profiles.find((p) => p.name === name.trim()) || null;
      loadForm(saved);
      await onUpdated();
      onNotify(
        apiKey.trim()
          ? `模型连接 “${name.trim()}” 已保存，API Key 已写入项目 .env 并热生效`
          : `模型连接 “${name.trim()}” 已保存`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteProfile = async (profileName: string) => {
    if (!settings) return;
    try {
      const res = await api.deleteModelProfile(settings.catalog_sha256, profileName);
      setConfirmDelete(null);
      setSettings(res.settings);
      setRouteDraft({
        text: res.settings.routes?.text || res.settings.default_text || '',
        vision: res.settings.routes?.vision || '',
        review: res.settings.routes?.review || '',
        writing: res.settings.routes?.writing || '',
        code: res.settings.routes?.code || '',
        image: res.settings.routes?.image || '',
      });
      if (selectedName === profileName) {
        loadForm(res.settings.profiles.find((p) => p.is_default) || res.settings.profiles[0] || null);
      }
      await onUpdated();
      onNotify(`已删除模型连接 “${profileName}”`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '删除连接失败', 'error');
    }
  };

  const credBadge = (src: ModelSettingsProfile['credential_source']) => {
    if (src === 'env') {
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[11px] text-emerald-400">
          <ShieldCheck className="h-3 w-3" />
          本地 .env 就绪
        </span>
      );
    }
    if (src === 'keyring') {
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-blue-500/30 bg-blue-500/10 px-2 py-0.5 text-[11px] text-blue-400">
          <KeyRound className="h-3 w-3" />
          凭据库就绪
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-400">
        未配置 Key
      </span>
    );
  };

  const handleSwitchConfigPath = async () => {
    try {
      setSwitchingPath(true);
      const res = await api.setModelsConfigPath(configPathDraft.trim());
      setSettings(res.settings);
      setConfigPathDraft(res.settings.path);
      if (res.settings.profiles.length > 0) {
        loadForm(res.settings.profiles.find((p) => p.is_default) || res.settings.profiles[0]);
      } else {
        loadForm(null);
      }
      await onUpdated();
      onNotify(`已切换配置文件至 ${res.settings.path}`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '切换配置文件失败', 'error');
    } finally {
      setSwitchingPath(false);
    }
  };

  return (
    <div className="flex h-full flex-col overflow-hidden">
      <header
        className="flex shrink-0 flex-col gap-2.5 border-b px-6 py-4"
        style={{ borderColor: 'var(--border-subtle)' }}
      >
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-4">
            <h1 className="text-[17px] font-semibold">模型与算力设置</h1>
            <div
              className="inline-flex rounded-xl border p-0.5 text-[12.5px]"
              style={{ borderColor: 'var(--border-subtle)', backgroundColor: 'var(--bg-surface)' }}
            >
              <button
                type="button"
                onClick={() => setActiveTab('models')}
                className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1 font-medium transition-colors cursor-pointer"
                style={{
                  backgroundColor: activeTab === 'models' ? 'var(--accent-soft)' : 'transparent',
                  color: activeTab === 'models' ? 'var(--accent)' : 'var(--text-secondary)',
                }}
              >
                <KeyRound className="h-3.5 w-3.5" />
                <span>模型与路由</span>
              </button>
              <button
                type="button"
                onClick={() => setActiveTab('hosts')}
                className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1 font-medium transition-colors cursor-pointer"
                style={{
                  backgroundColor: activeTab === 'hosts' ? 'var(--accent-soft)' : 'transparent',
                  color: activeTab === 'hosts' ? 'var(--accent)' : 'var(--text-secondary)',
                }}
              >
                <Cpu className="h-3.5 w-3.5" />
                <span>远端服务器 (SSH / GPU)</span>
              </button>
            </div>
          </div>
          {activeTab === 'models' && (
            <button
              onClick={() => void fetchSettings()}
              className="inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-[12.5px] cursor-pointer"
              style={{ borderColor: 'var(--border-subtle)', backgroundColor: 'var(--bg-surface)' }}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              <span>刷新</span>
            </button>
          )}
        </div>
        {activeTab === 'models' && (
          <div className="flex items-center gap-2">
            <span className="shrink-0 text-[12px]" style={{ color: 'var(--text-muted)' }}>
              配置文件：
            </span>
            <input
              value={configPathDraft}
              onChange={(e) => setConfigPathDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  void handleSwitchConfigPath();
                }
              }}
              placeholder="输入 models.toml 路径（如项目内 .local/models.toml）"
              className="flex-1 rounded-lg border px-2.5 py-1 font-mono text-[12px] outline-none"
              style={{ borderColor: 'var(--border-subtle)', backgroundColor: 'var(--bg-surface)' }}
            />
            <button
              onClick={() => void handleSwitchConfigPath()}
              disabled={switchingPath || configPathDraft.trim() === (settings?.path || '')}
              className="shrink-0 rounded-lg border px-3 py-1 text-[12px] font-medium disabled:opacity-40 cursor-pointer"
              style={{
                borderColor: 'var(--accent)',
                backgroundColor: 'var(--accent-soft)',
                color: 'var(--accent)',
              }}
            >
              {switchingPath ? '切换中…' : '切换路径'}
            </button>
          </div>
        )}
      </header>

      {activeTab === 'hosts' ? (
        <HostsSettingsTab onNotify={onNotify} />
      ) : loading ? (
        <div className="flex flex-1 items-center justify-center gap-2" style={{ color: 'var(--text-muted)' }}>
          <Loader2 className="h-4 w-4 animate-spin" />
          <span>读取配置中…</span>
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 overflow-hidden">
          {/* Left Profile List */}
          <div
            className="w-[270px] shrink-0 overflow-y-auto border-r p-3 space-y-1.5"
            style={{ borderColor: 'var(--border-subtle)', backgroundColor: 'var(--bg-sidebar)' }}
          >
            <button
              onClick={() => loadForm(null)}
              className="flex w-full items-center justify-center gap-1.5 rounded-xl border border-dashed px-3 py-2 text-[13px] font-medium transition-colors cursor-pointer"
              style={{
                borderColor: selectedName === '__new__' ? 'var(--accent)' : 'var(--border-strong)',
                color: selectedName === '__new__' ? 'var(--accent)' : 'var(--text-secondary)',
                backgroundColor: selectedName === '__new__' ? 'var(--accent-soft)' : 'transparent',
              }}
            >
              <Plus className="h-4 w-4" />
              <span>新建模型连接</span>
            </button>

            {(settings?.profiles || []).map((p) => {
              const active = selectedName === p.name;
              const canDelete = (settings?.profiles.length || 0) > 1;
              return (
                <div
                  key={p.name}
                  className="group relative rounded-xl border transition-colors"
                  style={{
                    backgroundColor: active ? 'var(--bg-surface)' : 'transparent',
                    borderColor: active ? 'var(--accent)' : 'var(--border-subtle)',
                  }}
                >
                  <button
                    onClick={() => loadForm(p)}
                    className="flex w-full flex-col gap-1 p-3 pr-9 text-left cursor-pointer"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-semibold text-[13.5px]">{p.name}</span>
                      {p.is_default && (
                        <span
                          className="shrink-0 rounded px-1.5 py-0.5 text-[10.5px] font-medium"
                          style={{ backgroundColor: 'var(--accent-soft)', color: 'var(--accent)' }}
                        >
                          默认
                        </span>
                      )}
                    </div>
                    <div className="truncate font-mono text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
                      {p.model}
                    </div>
                    <div className="mt-0.5">{credBadge(p.credential_source)}</div>
                  </button>
                  {canDelete && (
                    <button
                      type="button"
                      title="删除此模型连接"
                      onClick={(e) => {
                        e.stopPropagation();
                        setConfirmDelete(p.name);
                      }}
                      className="absolute right-2 top-2.5 rounded p-1 opacity-0 transition-opacity group-hover:opacity-75 hover:!opacity-100 text-rose-400 cursor-pointer"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                  {confirmDelete === p.name && (
                    <div
                      className="mx-2 mb-2 flex items-center justify-between rounded-lg border px-2.5 py-1.5 text-[11.5px]"
                      style={{ borderColor: 'var(--border-strong)', backgroundColor: 'var(--bg-surface-hover)' }}
                    >
                      <span>确认删除？</span>
                      <div className="flex gap-1.5">
                        <button
                          type="button"
                          onClick={() => setConfirmDelete(null)}
                          className="rounded px-1.5 py-0.5 opacity-75 hover:opacity-100 cursor-pointer"
                        >
                          取消
                        </button>
                        <button
                          type="button"
                          onClick={() => void handleDeleteProfile(p.name)}
                          className="rounded bg-rose-600 px-2 py-0.5 text-white hover:bg-rose-500 cursor-pointer"
                        >
                          删除
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          {/* Right Editor Form */}
          <div className="flex-1 overflow-y-auto p-6">
            <form onSubmit={handleSave} className="mx-auto max-w-[580px] space-y-4">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 text-[15px] font-semibold">
                  <Server className="h-4.5 w-4.5" style={{ color: 'var(--accent)' }} />
                  <span>{selectedName === '__new__' ? '新建模型连接' : `编辑连接：${selectedName}`}</span>
                </div>
                {currentProfile && credBadge(currentProfile.credential_source)}
              </div>

              <div className="grid grid-cols-1 gap-4">
                <label className="flex flex-col gap-1.5">
                  <span className="text-[12.5px] font-medium">连接名称</span>
                  <input
                    required
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="例如：blsc-flash 或 deepseek"
                    className="rounded-xl border px-3.5 py-2 text-[13.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
                  />
                </label>

                <label className="flex flex-col gap-1.5">
                  <span className="text-[12.5px] font-medium">Base URL（OpenAI 兼容接口）</span>
                  <input
                    required
                    value={baseUrl}
                    onChange={(e) => setBaseUrl(e.target.value)}
                    placeholder="https://llmapi.blsc.cn/v1"
                    className="rounded-xl border px-3.5 py-2 font-mono text-[13px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
                  />
                </label>

                <label className="flex flex-col gap-1.5">
                  <span className="text-[12.5px] font-medium">模型 ID</span>
                  <input
                    required
                    value={model}
                    onChange={(e) => setModel(e.target.value)}
                    placeholder="DeepSeek-V4.1-Flash-1017"
                    className="rounded-xl border px-3.5 py-2 font-mono text-[13px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
                  />
                </label>

                <label className="flex flex-col gap-1.5">
                  <span className="text-[12.5px] font-medium">
                    API Key（保存在项目本地 <code className="font-mono">.env</code>，不写入系统环境变量，保存即热生效）
                  </span>
                  <input
                    type="password"
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder={
                      currentProfile?.credential_source === 'env'
                        ? '已配置（来自项目 .env）；直接输入新 Key 可热覆盖，留空保持不变'
                        : currentProfile?.credential_source === 'keyring'
                        ? '已配置（凭据库）；输入新 Key 将迁入项目 .env，留空保持不变'
                        : '输入 API Key...'
                    }
                    className="rounded-xl border px-3.5 py-2 font-mono text-[13px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
                  />
                </label>

                <label className="flex flex-col gap-1.5">
                  <span className="text-[12px]" style={{ color: 'var(--text-muted)' }}>
                    .env 凭据键名（可选，仅标识存储在项目 .env 中的字段名，留空自动生成）
                  </span>
                  <input
                    value={apiKeyEnv}
                    onChange={(e) => setApiKeyEnv(e.target.value)}
                    placeholder="例如：OPENAI_CODEX_API_KEY（留空则自动生成）"
                    className="rounded-xl border px-3.5 py-1.5 font-mono text-[12px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
                  />
                </label>

                <label className="inline-flex items-center gap-2.5 pt-1 text-[13px] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={isDefault}
                    onChange={(e) => setIsDefault(e.target.checked)}
                    className="h-4 w-4 rounded"
                  />
                  <span>设为新建研究任务的默认文本模型</span>
                </label>
              </div>

              <div className="pt-2 flex items-center justify-between">
                <div className="flex items-center gap-1.5 text-[12px]" style={{ color: 'var(--text-muted)' }}>
                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" />
                  <span>凭据按 Base URL 隔离，不会泄露到会话日志或仓库中</span>
                </div>
                <button
                  type="submit"
                  disabled={saving}
                  className="inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-[13px] font-medium cursor-pointer disabled:opacity-50"
                  style={{ backgroundColor: 'var(--btn-primary-bg)', color: 'var(--btn-primary-fg)' }}
                >
                  {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
                  <span>保存连接</span>
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Role-Based Model Routes Card */}
      {activeTab === 'models' && settings && settings.profiles.length > 0 && (
        <div
          className="mx-4 mb-4 mt-3 shrink-0 rounded-2xl border p-4"
          style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
        >
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="min-w-0 flex-1">
              <h2 className="text-[14.5px] font-semibold">分角色模型路由（Routes）</h2>
              <p className="mt-0.5 text-[12px]" style={{ color: 'var(--text-muted)' }}>
                显式指定看图审图、AI 生图（架构主图/示意图）、独立复审、报告写作与代码各自使用的模型连接；留空表示跟随默认或未启用。
              </p>
            </div>
            <button
              type="button"
              disabled={savingRoutes}
              onClick={async () => {
                try {
                  setSavingRoutes(true);
                  const res = await api.saveModelRoutes(settings.catalog_sha256, routeDraft);
                  setSettings(res.settings);
                  await onUpdated();
                  onNotify('分角色模型路由已保存至 models.toml');
                } catch (err) {
                  onNotify(err instanceof Error ? err.message : '保存路由失败', 'error');
                } finally {
                  setSavingRoutes(false);
                }
              }}
              className="inline-flex shrink-0 items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-[12.5px] font-medium cursor-pointer disabled:opacity-50"
              style={{ backgroundColor: 'var(--btn-primary-bg)', color: 'var(--btn-primary-fg)' }}
            >
              {savingRoutes ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
              <span>保存路由</span>
            </button>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {[
              { key: 'text', label: '默认主模型 (text)', required: true, cap: 'text' },
              { key: 'vision', label: '视觉看图 / 自动审图 (vision)', required: false, cap: 'vision' },
              { key: 'image', label: 'AI 绘图 / 架构主图 (image)', required: false, cap: 'image_generate' },
              { key: 'review', label: '独立复审 (review)', required: false, cap: 'text' },
              { key: 'writing', label: '报告写作 (writing)', required: false, cap: 'text' },
              { key: 'code', label: '代码任务 (code)', required: false, cap: 'text' },
            ].map((role) => {
              const matching = settings.profiles.filter((p) => p.capabilities.includes(role.cap));
              const options = matching.length > 0 ? matching : settings.profiles;
              return (
                <label key={role.key} className="flex flex-col gap-1 text-[12px]">
                  <span style={{ color: 'var(--text-secondary)' }}>{role.label}</span>
                  <select
                    value={routeDraft[role.key] || ''}
                    onChange={(e) => setRouteDraft((prev) => ({ ...prev, [role.key]: e.target.value }))}
                    className="rounded-xl border px-2.5 py-1.5 font-mono text-[12.5px] outline-none"
                    style={{
                      backgroundColor: 'var(--bg-app)',
                      borderColor: 'var(--border-strong)',
                      color: 'var(--text-primary)',
                    }}
                  >
                    {!role.required && <option value="">跟随默认 / 未配置</option>}
                    {options.map((p) => (
                      <option key={p.name} value={p.name}>
                        {p.name} ({p.model})
                      </option>
                    ))}
                  </select>
                </label>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
