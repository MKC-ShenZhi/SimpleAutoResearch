import { useEffect, useState } from 'react';
import { Cpu, RefreshCw, Server, Terminal } from 'lucide-react';
import { api } from '../api';
import type { HostTelemetry } from '../types';

interface RemoteHostPanelProps {
  hostId: string | null;
  workerLive: boolean;
  lines: string[];
}

export function RemoteHostPanel({ hostId, workerLive, lines }: RemoteHostPanelProps) {
  const [telemetry, setTelemetry] = useState<HostTelemetry | null>(null);
  const [loading, setLoading] = useState(false);

  const refreshTelemetry = async () => {
    if (!hostId) return;
    try {
      setLoading(true);
      const data = await api.getHostTelemetry(hostId);
      setTelemetry(data);
    } catch {
      setTelemetry({
        host_id: hostId,
        status: 'offline',
        platform: 'linux',
        gpus: [],
        note: '无法获取远端主机遥测',
      });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!hostId) return;
    refreshTelemetry();
    if (!workerLive) return;
    const timer = window.setInterval(refreshTelemetry, 10000);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hostId, workerLive]);

  if (!hostId && lines.length === 0) return null;

  const primaryGpu = telemetry?.gpus?.[0];
  const memUsedGb = primaryGpu?.memory_used_mb != null ? (primaryGpu.memory_used_mb / 1024).toFixed(1) : null;
  const memTotalGb = primaryGpu?.memory_total_mb != null ? (primaryGpu.memory_total_mb / 1024).toFixed(0) : null;

  return (
    <div className="mb-4 grid grid-cols-1 gap-3 lg:grid-cols-12">
      {hostId && (
        <div
          className="rounded-xl border p-3.5 lg:col-span-5"
          style={{ borderColor: 'var(--border-subtle)', backgroundColor: 'var(--bg-surface)' }}
        >
          <div className="mb-2 flex items-center justify-between">
            <div className="flex items-center gap-2 text-[12px] font-semibold uppercase tracking-wider text-zinc-400">
              <Server className="h-3.5 w-3.5 text-emerald-400" />
              <span>HOST · {hostId}</span>
            </div>
            <div className="flex items-center gap-2">
              <span
                className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ${
                  telemetry?.status === 'online'
                    ? 'bg-emerald-500/15 text-emerald-400'
                    : 'bg-zinc-700/40 text-zinc-400'
                }`}
              >
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    telemetry?.status === 'online' ? 'bg-emerald-400' : 'bg-zinc-500'
                  }`}
                />
                {telemetry?.status || 'probing'}
              </span>
              <button
                onClick={refreshTelemetry}
                disabled={loading}
                title="刷新主机状态"
                className="rounded-md p-1 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-200 cursor-pointer"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              </button>
            </div>
          </div>

          {primaryGpu ? (
            <div className="space-y-1.5 font-mono text-[12px]">
              <div className="flex items-center gap-1.5 text-zinc-200">
                <Cpu className="h-3.5 w-3.5 text-sky-400" />
                <span className="truncate">
                  {primaryGpu.name}
                  {telemetry && telemetry.gpus.length > 1 ? ` ×${telemetry.gpus.length}` : ''}
                </span>
              </div>
              <div className="text-zinc-400">
                GPU {primaryGpu.utilization_pct != null ? `${Math.round(primaryGpu.utilization_pct)}%` : 'N/A'}
                {memUsedGb && memTotalGb ? ` · ${memUsedGb} / ${memTotalGb} GB VRAM` : ''}
              </div>
            </div>
          ) : (
            <div className="font-mono text-[12px] text-zinc-400">
              {telemetry?.note || 'SSH 远端执行节点已就绪（无 GPU 或正在探测）'}
            </div>
          )}
        </div>
      )}

      {lines.length > 0 && (
        <div
          className={`rounded-xl border p-3.5 ${hostId ? 'lg:col-span-7' : 'lg:col-span-12'}`}
          style={{ borderColor: 'var(--border-subtle)', backgroundColor: '#0c0c0e' }}
        >
          <div className="mb-2 flex items-center justify-between text-[11.5px] font-mono text-zinc-400">
            <span className="inline-flex items-center gap-1.5">
              <Terminal className="h-3.5 w-3.5 text-amber-400" />
              <span>{hostId ? `$ ssh ${hostId}` : 'Live Process Output'}</span>
            </span>
            <span>{lines.length} lines</span>
          </div>
          <pre className="max-h-40 overflow-y-auto whitespace-pre-wrap break-all font-mono text-[11.5px] leading-relaxed text-zinc-200">
            {lines.slice(-24).join('\n')}
          </pre>
        </div>
      )}
    </div>
  );
}
