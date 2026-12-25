import { useEffect, useState } from 'react';
import {
  CheckCircle2,
  Cpu,
  KeyRound,
  Loader2,
  Plus,
  Save,
  Server,
  ShieldCheck,
  Trash2,
  Wifi,
} from 'lucide-react';
import { api } from '../api';
import type { HostProbeResult, HostProfileSummary, HostsResponse } from '../types';

interface HostsSettingsTabProps {
  onNotify: (msg: string, tone?: 'info' | 'error') => void;
}

export function HostsSettingsTab({ onNotify }: HostsSettingsTabProps) {
  const [data, setData] = useState<HostsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [probing, setProbing] = useState<string | null>(null);
  const [probeResult, setProbeResult] = useState<Record<string, { ok: boolean; data?: HostProbeResult; error?: string }>>({});
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);

  const [selectedId, setSelectedId] = useState<string>('__new__');
  const [hostId, setHostId] = useState('');
  const [host, setHost] = useState('');
  const [port, setPort] = useState('22');
  const [user, setUser] = useState('');
  const [remoteRoot, setRemoteRoot] = useState('~/simple_ar_remote');
  const [pythonBin, setPythonBin] = useState('python3');
  const [identityFile, setIdentityFile] = useState('');
  const [passwordEnv, setPasswordEnv] = useState('');
  const [password, setPassword] = useState('');
  const [maxPullMb, setMaxPullMb] = useState('50');

  const loadForm = (item: HostProfileSummary | null) => {
    if (!item) {
      setSelectedId('__new__');
      setHostId('');
      setHost('');
      setPort('22');
      setUser('');
      setRemoteRoot('~/simple_ar_remote');
      setPythonBin('python3');
      setIdentityFile('');
      setPasswordEnv('');
      setPassword('');
      setMaxPullMb('50');
      return;
    }
    setSelectedId(item.host_id);
    setHostId(item.host_id);
    setHost(item.host);
    setPort(String(item.port || 22));
    setUser(item.user || '');
    setRemoteRoot(item.remote_root || '~/simple_ar_remote');
    setPythonBin(item.python || 'python3');
    setIdentityFile('');
    setPasswordEnv(item.password_env || '');
    setPassword('');
    setMaxPullMb(String(item.max_pull_file_mb ?? 50));
  };

  const fetchHosts = async () => {
    try {
      setLoading(true);
      const res = await api.getHosts();
      setData(res);
      if (res.hosts.length > 0) {
        const target = res.hosts.find((h) => h.host_id === selectedId) || res.hosts[0];
        loadForm(target);
      } else {
        loadForm(null);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '读取远端节点列表失败', 'error');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void fetchHosts();
  }, []);

  const currentHost = data?.hosts.find((h) => h.host_id === selectedId) || null;

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      setSaving(true);
      const res = await api.saveHost({
        host_id: hostId.trim(),
        host: host.trim(),
        port: parseInt(port, 10) || 22,
        user: user.trim(),
        remote_root: remoteRoot.trim() || '~/simple_ar_remote',
        python: pythonBin.trim() || 'python3',
        identity_file: identityFile.trim(),
        password_env: passwordEnv.trim(),
        password: password.trim(),
        max_pull_file_mb: parseFloat(maxPullMb) || 50,
      });
      setData(res);
      const saved = res.hosts.find((h) => h.host_id === hostId.trim()) || null;
      loadForm(saved);
      onNotify(
        password.trim()
          ? `远端节点 “${hostId.trim()}” 已保存，SSH 密码已热更新至项目 .env（免重启生效）`
          : `远端节点 “${hostId.trim()}” 已保存`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '保存远端节点失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (id: string) => {
    try {
      const res = await api.deleteHost(id);
      setConfirmDelete(null);
      setData(res);
      if (selectedId === id) {
        loadForm(res.hosts[0] || null);
      }
      onNotify(`已删除远端节点 “${id}”`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '删除远端节点失败', 'error');
    }
  };

  const handleProbe = async (id: string) => {
    try {
      setProbing(id);
      const res = await api.probeHost(id);
      setProbeResult((prev) => ({ ...prev, [id]: { ok: true, data: res } }));
      onNotify(`节点 “${id}” 连通正常${res.gpu_summary ? `（${res.gpu_summary}）` : ''}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : '探针检测失败';
      setProbeResult((prev) => ({ ...prev, [id]: { ok: false, error: msg } }));
      onNotify(msg, 'error');
    } finally {
      setProbing(null);
    }
  };

  if (loading) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2" style={{ color: 'var(--text-muted)' }}>
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>读取远端算力节点中…</span>
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 overflow-hidden">
      {/* Left Host List */}
      <div
        className="w-[270px] shrink-0 overflow-y-auto border-r p-3 space-y-1.5"
        style={{ borderColor: 'var(--border-subtle)', backgroundColor: 'var(--bg-sidebar)' }}
      >
        <button
          onClick={() => loadForm(null)}
          className="flex w-full items-center justify-center gap-1.5 rounded-xl border border-dashed px-3 py-2 text-[13px] font-medium transition-colors cursor-pointer"
          style={{
            borderColor: selectedId === '__new__' ? 'var(--accent)' : 'var(--border-strong)',
            color: selectedId === '__new__' ? 'var(--accent)' : 'var(--text-secondary)',
            backgroundColor: selectedId === '__new__' ? 'var(--accent-soft)' : 'transparent',
          }}
        >
          <Plus className="h-4 w-4" />
          <span>添加远端服务器</span>
        </button>

        {(data?.hosts || []).map((h) => {
          const active = selectedId === h.host_id;
          const probe = probeResult[h.host_id];
          return (
            <div
              key={h.host_id}
              className="group relative rounded-xl border transition-colors"
              style={{
                backgroundColor: active ? 'var(--bg-surface)' : 'transparent',
                borderColor: active ? 'var(--accent)' : 'var(--border-subtle)',
              }}
            >
              <button
                onClick={() => loadForm(h)}
                className="flex w-full flex-col gap-1 p-3 pr-9 text-left cursor-pointer"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-semibold text-[13.5px]">{h.host_id}</span>
                </div>
                <div className="truncate font-mono text-[11px]" style={{ color: 'var(--text-muted)' }}>
                  {h.user ? `${h.user}@` : ''}{h.host}:{h.port}
                </div>
                <div className="mt-0.5 flex flex-wrap items-center gap-1.5">
                  {h.credential_ready ? (
                    <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10.5px] text-emerald-400">
                      <ShieldCheck className="h-3 w-3" />
                      {h.auth_mode === 'password_env' ? '本地 .env 密码就绪' : '密钥/SSH 就绪'}
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[10.5px] text-amber-400">
                      <KeyRound className="h-3 w-3" />
                      待填密码
                    </span>
                  )}
                  {probe && (
                    <span
                      className={`rounded-full px-1.5 py-0.5 text-[10px] ${
                        probe.ok ? 'bg-emerald-500/15 text-emerald-400' : 'bg-rose-500/15 text-rose-400'
                      }`}
                    >
                      {probe.ok ? '在线' : '离线'}
                    </span>
                  )}
                </div>
              </button>
              <button
                type="button"
                title="删除此远端节点"
                onClick={(e) => {
                  e.stopPropagation();
                  setConfirmDelete(h.host_id);
                }}
                className="absolute right-2 top-2.5 rounded p-1 opacity-0 transition-opacity group-hover:opacity-75 hover:!opacity-100 text-rose-400 cursor-pointer"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
              {confirmDelete === h.host_id && (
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
                      onClick={() => void handleDelete(h.host_id)}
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

      {/* Right Host Editor */}
      <div className="flex-1 overflow-y-auto p-6">
        <form onSubmit={handleSave} className="mx-auto max-w-[600px] space-y-4">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-[15px] font-semibold">
              <Server className="h-4.5 w-4.5" style={{ color: 'var(--accent)' }} />
              <span>{selectedId === '__new__' ? '添加远端 SSH / GPU 服务器' : `编辑节点：${selectedId}`}</span>
            </div>
            {currentHost && (
              <button
                type="button"
                disabled={probing === currentHost.host_id}
                onClick={() => void handleProbe(currentHost.host_id)}
                className="inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-[12px] font-medium cursor-pointer disabled:opacity-50"
                style={{ borderColor: 'var(--border-strong)', backgroundColor: 'var(--bg-surface)' }}
              >
                {probing === currentHost.host_id ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Wifi className="h-3.5 w-3.5 text-emerald-400" />
                )}
                <span>测试连通 & GPU</span>
              </button>
            )}
          </div>

          {currentHost && probeResult[currentHost.host_id] && (
            <div
              className="rounded-xl border px-3.5 py-2.5 text-[12px]"
              style={{ borderColor: 'var(--border-subtle)', backgroundColor: 'var(--bg-surface)' }}
            >
              {probeResult[currentHost.host_id].ok && probeResult[currentHost.host_id].data ? (
                <div className="flex flex-wrap items-center gap-3 text-emerald-400">
                  <span className="inline-flex items-center gap-1 font-medium">
                    <CheckCircle2 className="h-3.5 w-3.5" /> SSH 连通正常（{probeResult[currentHost.host_id].data!.platform}）
                  </span>
                  {probeResult[currentHost.host_id].data!.gpu_summary && (
                    <span className="inline-flex items-center gap-1 font-mono text-[11.5px]" style={{ color: 'var(--text-secondary)' }}>
                      <Cpu className="h-3.5 w-3.5 text-blue-400" />
                      {probeResult[currentHost.host_id].data!.gpu_summary}
                    </span>
                  )}
                </div>
              ) : (
                <div className="text-rose-400">
                  连接失败：{probeResult[currentHost.host_id].error || '请检查地址、端口、用户名或密码'}
                </div>
              )}
            </div>
          )}

          <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
            <label className="flex flex-col gap-1.5">
              <span className="text-[12.5px] font-medium">节点 ID</span>
              <input
                required
                value={hostId}
                onChange={(e) => setHostId(e.target.value)}
                placeholder="例如：paratera-5090"
                className="rounded-xl border px-3 py-2 font-mono text-[13px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
              />
            </label>

            <label className="flex flex-col gap-1.5">
              <span className="text-[12.5px] font-medium">SSH 端口</span>
              <input
                required
                type="number"
                min={1}
                max={65535}
                value={port}
                onChange={(e) => setPort(e.target.value)}
                className="rounded-xl border px-3 py-2 font-mono text-[13px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
              />
            </label>

            <label className="flex flex-col gap-1.5 sm:col-span-2">
              <span className="text-[12.5px] font-medium">服务器地址（Host / IP）</span>
              <input
                required
                value={host}
                onChange={(e) => setHost(e.target.value)}
                placeholder="例如：ssh.zw1.paratera.com"
                className="rounded-xl border px-3 py-2 font-mono text-[13px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
              />
            </label>

            <label className="flex flex-col gap-1.5">
              <span className="text-[12.5px] font-medium">登录用户名（User）</span>
              <input
                value={user}
                onChange={(e) => setUser(e.target.value)}
                placeholder="例如：root@ackcs-xxxx"
                className="rounded-xl border px-3 py-2 font-mono text-[13px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
              />
            </label>

            <label className="flex flex-col gap-1.5">
              <span className="text-[12.5px] font-medium">远端 Python 路径</span>
              <input
                value={pythonBin}
                onChange={(e) => setPythonBin(e.target.value)}
                placeholder="python3"
                className="rounded-xl border px-3 py-2 font-mono text-[13px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
              />
            </label>

            <label className="flex flex-col gap-1.5 sm:col-span-2">
              <span className="text-[12.5px] font-medium">远端任务根目录（remote_root）</span>
              <input
                value={remoteRoot}
                onChange={(e) => setRemoteRoot(e.target.value)}
                placeholder="/root/shared-nvme/sar_remote"
                className="rounded-xl border px-3 py-2 font-mono text-[13px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
              />
            </label>

            <label className="flex flex-col gap-1.5 sm:col-span-2">
              <span className="text-[12.5px] font-medium">
                SSH 密码（写入项目本地 <code className="font-mono">.env</code>，不写入系统环境变量，保存即热生效）
              </span>
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={
                  currentHost?.credential_ready && currentHost.auth_mode === 'password_env'
                    ? '已配置密码；如需更换新密码直接在此输入覆盖，留空保持不变'
                    : '输入 SSH 登录密码（使用私钥登录可留空）'
                }
                className="rounded-xl border px-3 py-2 font-mono text-[13px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
              />
            </label>

            <label className="flex flex-col gap-1.5">
              <span className="text-[12px]" style={{ color: 'var(--text-muted)' }}>
                密码键名（可选，对应 .env 字段）
              </span>
              <input
                value={passwordEnv}
                onChange={(e) => setPasswordEnv(e.target.value)}
                placeholder="留空自动生成，如 PARATERA_SSH_PASSWORD"
                className="rounded-xl border px-3 py-1.5 font-mono text-[12px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
              />
            </label>

            <label className="flex flex-col gap-1.5">
              <span className="text-[12px]" style={{ color: 'var(--text-muted)' }}>
                SSH 私钥路径（可选，免密登录）
              </span>
              <input
                value={identityFile}
                onChange={(e) => setIdentityFile(e.target.value)}
                placeholder="例如：~/.ssh/id_ed25519"
                className="rounded-xl border px-3 py-1.5 font-mono text-[12px] outline-none"
                style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
              />
            </label>
          </div>

          <div className="pt-2 flex items-center justify-between gap-2">
            <div className="text-[11.5px] truncate" style={{ color: 'var(--text-muted)' }}>
              配置文件：{data?.source_path || '.local/hosts.toml'}
            </div>
            <button
              type="submit"
              disabled={saving}
              className="inline-flex shrink-0 items-center gap-1.5 rounded-xl px-4 py-2 text-[13px] font-medium cursor-pointer disabled:opacity-50"
              style={{ backgroundColor: 'var(--btn-primary-bg)', color: 'var(--btn-primary-fg)' }}
            >
              {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
              <span>保存节点</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
