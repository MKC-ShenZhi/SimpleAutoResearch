import { useEffect, useRef, useState } from 'react';
import {
  CheckCircle2,
  ChevronDown,
  Eye,
  Globe,
  ShieldCheck,
  SlidersHorizontal,
  Terminal,
} from 'lucide-react';
import type { TaskSnapshot } from '../types';

interface CapabilitiesPopoverProps {
  snapshot: TaskSnapshot;
  requireReview: boolean;
  visionAvailable: boolean;
  busy: string | null;
  onGrantAccess: (kind: 'execution' | 'network' | 'vision') => Promise<void>;
  onToggleAutoApprove: () => Promise<void>;
  onToggleRequireReview: () => void;
}

export function CapabilitiesPopover({
  snapshot,
  requireReview,
  visionAvailable,
  busy,
  onGrantAccess,
  onToggleAutoApprove,
  onToggleRequireReview,
}: CapabilitiesPopoverProps) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ left: number; bottom: number } | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  const allowExec = Boolean(snapshot.access?.allow_execution);
  const allowNet = Boolean(snapshot.access?.allow_network);
  const allowVision = Boolean(snapshot.access?.allow_vision);
  const autoApprove = Boolean(snapshot.auto_approve);

  const enabledCount =
    (allowExec ? 1 : 0) +
    (allowExec && autoApprove ? 1 : 0) +
    (allowNet ? 1 : 0) +
    (allowVision ? 1 : 0) +
    (requireReview ? 1 : 0);

  useEffect(() => {
    if (!open) return;
    const updatePos = () => {
      const rect = containerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const width = 276;
      const left = Math.max(12, Math.min(rect.left, window.innerWidth - width - 12));
      const bottom = Math.max(12, window.innerHeight - rect.top + 8);
      setPos({ left, bottom });
    };
    const onPointerDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    updatePos();
    window.addEventListener('resize', updatePos);
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('resize', updatePos);
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  const rows = [
    {
      key: 'execution',
      icon: Terminal,
      label: '允许执行',
      desc: allowExec ? '已授予代码与命令执行权限' : '允许运行脚本与实验命令',
      active: allowExec,
      disabled: busy !== null || snapshot.worker_live || allowExec,
      onClick: () => {
        if (!allowExec) void onGrantAccess('execution');
      },
    },
    ...(allowExec
      ? [
          {
            key: 'auto-approve',
            icon: CheckCircle2,
            label: '自动批准',
            desc: '授权范围内的命令免逐条弹窗',
            active: autoApprove,
            disabled: busy !== null,
            onClick: () => void onToggleAutoApprove(),
          },
        ]
      : []),
    {
      key: 'network',
      icon: Globe,
      label: '联网检索',
      desc: allowNet ? '已开启 arXiv / OpenAlex 检索' : '允许检索学术论文与公开资料',
      active: allowNet,
      disabled: busy !== null || snapshot.worker_live || allowNet,
      onClick: () => {
        if (!allowNet) void onGrantAccess('network');
      },
    },
    {
      key: 'vision',
      icon: Eye,
      label: visionAvailable && !allowVision ? '自动审图（推荐）' : '自动审图',
      desc: allowVision ? '已开启多模态图表视觉检查' : '中途开启多模态视觉审图能力',
      active: allowVision,
      disabled: busy !== null || snapshot.worker_live || allowVision,
      onClick: () => {
        if (!allowVision) void onGrantAccess('vision');
      },
    },
    {
      key: 'review',
      icon: ShieldCheck,
      label: '独立复核',
      desc: '本次追问交付前要求独立审稿',
      active: requireReview,
      disabled: false,
      onClick: onToggleRequireReview,
    },
  ];

  return (
    <div ref={containerRef} className="relative inline-flex items-center">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[12px] transition-colors cursor-pointer"
        style={{
          backgroundColor: open ? 'var(--bg-surface-hover)' : 'var(--bg-app)',
          borderColor: open ? 'var(--border-strong)' : 'var(--border-subtle)',
          color: 'var(--text-primary)',
        }}
      >
        <SlidersHorizontal className="h-3.5 w-3.5" style={{ color: 'var(--accent)' }} />
        <span>权限与能力</span>
        <span
          className="rounded-md px-1.5 py-0.2 font-mono text-[11px]"
          style={{ backgroundColor: 'var(--accent-soft)', color: 'var(--accent)' }}
        >
          {enabledCount}
        </span>
        <ChevronDown className={`h-3 w-3 opacity-60 transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && pos && (
        <div
          className="fixed z-50 w-[276px] rounded-2xl border p-2 shadow-2xl"
          style={{
            left: `${pos.left}px`,
            bottom: `${pos.bottom}px`,
            backgroundColor: 'var(--bg-surface)',
            borderColor: 'var(--border-strong)',
            color: 'var(--text-primary)',
          }}
        >
          <div className="mb-1.5 flex items-center justify-between px-2 pt-1 text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
            <span>会话权限与能力开关</span>
            {snapshot.worker_live && <span className="text-[10.5px]">暂停后可增授权限</span>}
          </div>
          <div className="space-y-1">
            {rows.map((row) => {
              const Icon = row.icon;
              return (
                <button
                  key={row.key}
                  type="button"
                  disabled={row.disabled}
                  onClick={row.onClick}
                  className="flex w-full items-center justify-between gap-2.5 rounded-xl px-2.5 py-2 text-left transition-colors hover:bg-zinc-800/60 disabled:opacity-65 cursor-pointer disabled:cursor-default"
                >
                  <div className="flex min-w-0 items-start gap-2">
                    <Icon
                      className="mt-0.5 h-3.5 w-3.5 shrink-0"
                      style={{ color: row.active ? 'var(--accent)' : 'var(--text-muted)' }}
                    />
                    <div className="min-w-0">
                      <div className="text-[12.5px] font-medium leading-tight">{row.label}</div>
                      <div className="mt-0.5 truncate text-[11px]" style={{ color: 'var(--text-muted)' }}>
                        {row.desc}
                      </div>
                    </div>
                  </div>
                  <span
                    className={`shrink-0 rounded-full px-2 py-0.5 text-[10.5px] font-medium ${
                      row.active
                        ? 'bg-emerald-500/15 text-emerald-400'
                        : 'bg-zinc-800 text-zinc-400'
                    }`}
                  >
                    {row.active ? '已开' : '开启'}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
