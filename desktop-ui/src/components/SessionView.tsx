import { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowUp,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cpu,
  FileText,
  GitFork,
  Globe,
  Loader2,
  PanelRight,
  Pause,
  Play,
  ShieldAlert,
  ShieldCheck,
  Square,
  Terminal,
  Wrench,
  XCircle,
} from 'lucide-react';
import { api } from '../api';
import type { DeliveryFile, DeliverySnapshot, MetaResponse, TaskSnapshot } from '../types';
import { summarizeResources } from '../utils/resources';
import { BudgetRingPopover } from './BudgetRingPopover';
import { CapabilitiesPopover } from './CapabilitiesPopover';
import { FileContextMenu, type FileContextMenuState } from './FileContextMenu';
import { MarkdownView } from './MarkdownView';
import { RemoteHostPanel } from './RemoteHostPanel';
import { TimelineFeed } from './TimelineFeed';

interface SessionViewProps {
  meta: MetaResponse | null;
  snapshot: TaskSnapshot;
  delivery: DeliverySnapshot | null;
  drawerOpen: boolean;
  onToggleDrawer: () => void;
  onSelectArtifact: (file: DeliveryFile) => void;
  onReuseVersion?: (origin: { from_session: string; reuse_version: number; reuse: string[]; label: string }) => void;
  onReload: () => Promise<void>;
  onNotify: (msg: string, tone?: 'info' | 'error') => void;
}

function formatStatus(status: string, live: boolean): { text: string; cls: string } {
  if (live) return { text: '运行中', cls: 'bg-blue-500/15 text-blue-400 border-blue-500/30' };
  switch (status) {
    case 'running':
      return { text: '待继续', cls: 'bg-amber-500/15 text-amber-400 border-amber-500/30' };
    case 'created':
      return { text: '待启动', cls: 'bg-slate-500/15 text-slate-400 border-slate-500/30' };
    case 'completed':
      return { text: '已完成', cls: 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30' };
    case 'partial':
      return { text: '部分交付', cls: 'bg-amber-500/15 text-amber-400 border-amber-500/30' };
    case 'paused':
      return { text: '已暂停', cls: 'bg-amber-500/15 text-amber-400 border-amber-500/30' };
    case 'blocked':
      return { text: '待审批 / 阻塞', cls: 'bg-orange-500/15 text-orange-400 border-orange-500/30' };
    case 'failed':
      return { text: '失败', cls: 'bg-rose-500/15 text-rose-400 border-rose-500/30' };
    default:
      return { text: status, cls: 'bg-slate-500/15 text-slate-400 border-slate-500/30' };
  }
}

export function SessionView({
  meta,
  snapshot,
  delivery,
  drawerOpen,
  onToggleDrawer,
  onSelectArtifact,
  onReuseVersion,
  onReload,
  onNotify,
}: SessionViewProps) {
  const [feedback, setFeedback] = useState('');
  const [requireReview, setRequireReview] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);

  const [toolsExpanded, setToolsExpanded] = useState(false);
  const [expandedToolIdx, setExpandedToolIdx] = useState<number | null>(null);

  const [rememberExec, setRememberExec] = useState(false);
  const [rejectReason, setRejectReason] = useState('');
  const [showRejectBox, setShowRejectBox] = useState(false);
  const [extraTurns, setExtraTurns] = useState('15');
  const [extraTokens, setExtraTokens] = useState('500000');
  const [fileCtxMenu, setFileCtxMenu] = useState<FileContextMenuState | null>(null);
  const streamRef = useRef<HTMLDivElement>(null);
  const stickToBottomRef = useRef(true);

  const handleStreamScroll = () => {
    const el = streamRef.current;
    if (!el) return;
    stickToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
  };

  useEffect(() => {
    stickToBottomRef.current = true;
    const raf = requestAnimationFrame(() => {
      const el = streamRef.current;
      if (el) el.scrollTop = el.scrollHeight;
    });
    return () => cancelAnimationFrame(raf);
  }, [snapshot.task]);

  const streamTailKey = [
    snapshot.task,
    snapshot.timeline?.length ?? 0,
    snapshot.replies?.length ?? 0,
    snapshot.activity_total,
    snapshot.feedback_submissions?.length ?? 0,
    delivery ? `${delivery.current ? 1 : 0}:${delivery.files.length}:${delivery.summary?.length ?? 0}` : '',
    snapshot.live_progress?.message ?? '',
    snapshot.approval?.token ?? '',
  ].join('|');

  useEffect(() => {
    if (!stickToBottomRef.current) return;
    const raf = requestAnimationFrame(() => {
      const el = streamRef.current;
      if (el && stickToBottomRef.current) {
        el.scrollTop = el.scrollHeight;
      }
    });
    return () => cancelAnimationFrame(raf);
  }, [streamTailKey]);

  const statusBadge = formatStatus(snapshot.manifest.status, snapshot.worker_live);
  const resSummary = summarizeResources(snapshot.resources);
  const usedTokens = resSummary.totalTokens;
  const usedCalls = resSummary.llmRequests;
  const remaining = snapshot.resources?.remaining || {};
  const needsMoreBudget =
    !snapshot.worker_live &&
    snapshot.manifest.status === 'paused' &&
    ((typeof remaining.llm_requests === 'number' && remaining.llm_requests <= 0) ||
      (typeof remaining.total_tokens === 'number' && remaining.total_tokens < 25000) ||
      /allowance|budget|exhausted/i.test(snapshot.manifest.status_reason || ''));
  const hasInterruptedProcess =
    !snapshot.worker_live &&
    /Process is live or unknown|live or unknown; cannot replay/i.test(
      `${snapshot.manifest.status_reason || ''} ${snapshot.worker_error || ''}`
    );

  const handleReconcileInterrupted = async () => {
    try {
      setBusy('reconcile');
      const res = await api.reconcileInterruptedProcess(snapshot.task, true);
      onNotify(res.message || '已确认中断进程结束并继续执行');
      await onReload();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '恢复中断进程失败', 'error');
    } finally {
      setBusy(null);
    }
  };

  const handlePause = async () => {
    try {
      setBusy('stop');
      const res = await api.stopTask(snapshot.task);
      onNotify(res.message || '已请求在安全边界暂停');
      await onReload();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '暂停失败', 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleResume = async () => {
    try {
      setBusy('resume');
      const res = await api.resumeTask(snapshot.task);
      onNotify(res.message || '已恢复执行');
      await onReload();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '恢复失败', 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleApprove = async () => {
    if (!snapshot.approval) return;
    try {
      setBusy('approve');
      await api.approveExecution(snapshot.task, snapshot.approval.token, rememberExec);
      setRememberExec(false);
      onNotify('已批准执行，任务继续推进');
      await onReload();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '批准失败', 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleReject = async () => {
    if (!snapshot.approval) return;
    try {
      setBusy('reject');
      await api.rejectExecution(snapshot.task, snapshot.approval.token, rejectReason.trim());
      setRejectReason('');
      setShowRejectBox(false);
      onNotify('已拒绝该命令提案');
      await onReload();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '拒绝失败', 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleGrantAccess = async (kind: 'execution' | 'network' | 'vision') => {
    try {
      setBusy(`grant-${kind}`);
      await api.grantAccess(
        snapshot.task,
        kind === 'execution'
          ? { allow_execution: true, auto_approve: true }
          : kind === 'network'
            ? { allow_network: true }
            : { allow_vision: true }
      );
      onNotify(
        kind === 'execution'
          ? '已为本会话开启允许执行（自动批准）'
          : kind === 'network'
            ? '已为本会话开启联网检索'
            : '已为本会话开启自动审图'
      );
      await onReload();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '开启权限失败', 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleAuthorizeBudget = async () => {
    const allowances: { llm_requests?: number; total_tokens?: number } = {};
    const turns = parseInt(extraTurns, 10);
    const tokens = parseInt(extraTokens, 10);
    if (!Number.isNaN(turns) && turns > 0) allowances.llm_requests = turns;
    if (!Number.isNaN(tokens) && tokens > 0) allowances.total_tokens = tokens;
    if (!allowances.llm_requests && !allowances.total_tokens) {
      onNotify('请填写大于 0 的追加轮次或 Token 额度', 'error');
      return;
    }
    try {
      setBusy('authorize');
      const res = await api.authorizeRemaining(snapshot.task, allowances, true);
      onNotify(res.message || '已追加额度并继续执行');
      await onReload();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '追加额度失败', 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleAuthorizeDirect = async (
    allowances: { llm_requests?: number; total_tokens?: number },
    autoResume: boolean
  ) => {
    try {
      setBusy('authorize');
      const res = await api.authorizeRemaining(snapshot.task, allowances, autoResume);
      onNotify(res.message || (autoResume ? '已追加额度并继续执行' : '已追加剩余额度'));
      await onReload();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '追加额度失败', 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleToggleAutoApprove = async () => {
    try {
      setBusy('auto-approve');
      const next = !snapshot.auto_approve;
      await api.setAutoApprove(snapshot.task, next);
      onNotify(next ? '已开启命令自动批准' : '已改为手动逐条审批');
      await onReload();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '切换审批模式失败', 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleSendFeedback = async () => {
    if (!feedback.trim()) return;
    try {
      setBusy('feedback');
      const res = await api.sendFeedback(snapshot.task, feedback.trim(), requireReview);
      setFeedback('');
      onNotify(res.message || '反馈已提交');
      await onReload();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : '提交反馈失败', 'error');
    } finally {
      setBusy(null);
    }
  };

  const handleSwitchModel = async (targetSelector: string) => {
    const profile = meta?.profiles.find((p) => p.selector === targetSelector);
    if (!profile || targetSelector === snapshot.model) return;
    try {
      setBusy('switch');
      await api.switchModel(snapshot.task, profile.selector, profile.binding_id, '桌面端切换模型');
      onNotify(`已切换会话模型至 ${profile.model}`);
      await onReload();
    } catch (err) {
      const msg = err instanceof Error ? err.message : '切换模型失败';
      if (msg.includes('Reconcile pending')) {
        onNotify('当前会话存在未结算的失败/待处理调用，按账本安全规则暂不可直接换模；建议新建研究会话使用新模型。', 'error');
      } else {
        onNotify(msg, 'error');
      }
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="flex h-full min-w-0 flex-1 flex-col">
      {/* Top Sticky Header */}
      <header
        className="flex shrink-0 items-center justify-between gap-3 border-b px-5 py-3"
        style={{
          backgroundColor: 'var(--bg-app)',
          borderColor: 'var(--border-subtle)',
        }}
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <h2 className="truncate text-[15px] font-semibold" title={snapshot.manifest.topic || snapshot.task}>
            {snapshot.manifest.topic || snapshot.task}
          </h2>
          <span className={`shrink-0 rounded-full border px-2 py-0.5 text-[11.5px] font-medium ${statusBadge.cls}`}>
            {statusBadge.text}
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          {/* Token & Calls Mini Pill */}
          <div
            className="hidden sm:inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11.5px] font-mono"
            style={{
              backgroundColor: 'var(--bg-surface)',
              borderColor: 'var(--border-subtle)',
              color: 'var(--text-muted)',
            }}
            title="已结算模型调用次数与 Token 用量"
          >
            <span>{usedCalls} 次</span>
            <span>·</span>
            <span>{usedTokens.toLocaleString()} tok</span>
          </div>

          {/* Pause / Resume Button */}
          {snapshot.worker_live ? (
            <button
              onClick={handlePause}
              disabled={busy === 'stop' || snapshot.stop_requested}
              className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-[12.5px] font-medium text-amber-400 cursor-pointer disabled:opacity-50"
            >
              <Pause className="h-3.5 w-3.5" />
              <span>{snapshot.stop_requested ? '暂停中…' : '暂停'}</span>
            </button>
          ) : snapshot.manifest.status !== 'completed' ? (
            <button
              onClick={handleResume}
              disabled={busy === 'resume'}
              className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-[12.5px] font-medium cursor-pointer disabled:opacity-50"
              style={{ backgroundColor: 'var(--btn-primary-bg)', color: 'var(--btn-primary-fg)' }}
            >
              {busy === 'resume' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
              <span>继续</span>
            </button>
          ) : null}

          {/* Reuse Latest Delivery */}
          {onReuseVersion && delivery?.versions && delivery.versions.length > 0 && (
            <button
              onClick={() => {
                const versions = delivery.versions || [];
                const latest = versions[versions.length - 1];
                if (latest?.origin) {
                  onReuseVersion({
                    ...latest.origin,
                    label: snapshot.manifest.topic || snapshot.task,
                  });
                }
              }}
              title="基于本会话最新交付成果与 SKILL.md 新建研究"
              className="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[12.5px] transition-colors cursor-pointer"
              style={{
                backgroundColor: 'var(--bg-surface)',
                borderColor: 'var(--border-subtle)',
                color: 'var(--text-secondary)',
              }}
            >
              <GitFork className="h-3.5 w-3.5" />
              <span className="hidden md:inline">复用</span>
            </button>
          )}

          {/* Toggle Right Artifact Drawer */}
          <button
            onClick={onToggleDrawer}
            title={drawerOpen ? '收起成果与文件面板' : '展开成果与文件面板'}
            className="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[12.5px] transition-colors cursor-pointer"
            style={{
              backgroundColor: drawerOpen ? 'var(--accent-soft)' : 'var(--bg-surface)',
              borderColor: drawerOpen ? 'var(--accent)' : 'var(--border-subtle)',
              color: drawerOpen ? 'var(--accent)' : 'var(--text-secondary)',
            }}
          >
            <PanelRight className="h-3.5 w-3.5" />
            <span className="hidden md:inline">成果</span>
          </button>
        </div>
      </header>

      {/* Main Conversation & Activity Stream */}
      <div ref={streamRef} onScroll={handleStreamScroll} className="flex-1 overflow-y-auto px-5 py-6">
        <div className="mx-auto max-w-[780px] space-y-5">
          {/* Worker Error Banner */}
          {snapshot.worker_error && (
            <div className="flex items-start gap-2.5 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-[13px] text-rose-400">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{snapshot.worker_error}</span>
            </div>
          )}

          {/* User Requests & Borderless Interleaved Timeline Stream */}
          {snapshot.requests.map((req, idx) => {
            const turnTimeline = (snapshot.timeline || []).filter(
              (t) =>
                t.request_count === idx + 1 ||
                (idx === snapshot.requests.length - 1 && t.request_count > snapshot.requests.length)
            );
            const fallbackReplies = (snapshot.replies || []).filter(
              (r) =>
                r.request_count === idx + 1 ||
                (idx === snapshot.requests.length - 1 && r.request_count > snapshot.requests.length)
            );
            return (
              <div key={idx} className="space-y-4">
                <div className="flex justify-end">
                  <div
                    className="max-w-[85%] rounded-2xl rounded-tr-sm border px-4 py-2.5 text-[14px] leading-relaxed"
                    style={{
                      backgroundColor: 'var(--bg-surface-hover)',
                      borderColor: 'var(--border-subtle)',
                    }}
                  >
                    <div className="mb-1 text-[11px] font-medium" style={{ color: 'var(--text-muted)' }}>
                      {idx === 0 ? '初始研究目标' : `追问与反馈 #${idx}`}
                    </div>
                    <div className="whitespace-pre-wrap">{req}</div>
                  </div>
                </div>

                {turnTimeline.length > 0 ? (
                  <TimelineFeed
                    turns={turnTimeline}
                    workerLive={snapshot.worker_live && idx === snapshot.requests.length - 1}
                  />
                ) : (
                  fallbackReplies.map((reply) => (
                    <div key={reply.turn} className="px-1 text-[14px] leading-relaxed">
                      <MarkdownView content={reply.content} />
                    </div>
                  ))
                )}
              </div>
            );
          })}

          {/* Status Reason Note */}
          {snapshot.manifest.status_reason && (
            <div
              className="rounded-xl border px-4 py-2.5 text-[12.5px]"
              style={{
                backgroundColor: 'var(--bg-surface)',
                borderColor: 'var(--border-subtle)',
                color: 'var(--text-secondary)',
              }}
            >
              <span className="font-medium" style={{ color: 'var(--text-primary)' }}>
                当前状态说明：
              </span>
              {snapshot.manifest.status_reason}
            </div>
          )}

          {/* Budget Continuation Card */}
          {needsMoreBudget && (
            <div
              className="rounded-xl border px-4 py-3 text-[12.5px] space-y-2.5"
              style={{
                backgroundColor: 'var(--bg-surface)',
                borderColor: 'var(--accent)',
              }}
            >
              <div className="font-medium" style={{ color: 'var(--text-primary)' }}>
                额度已达上限，可在原会话追加剩余额度并无缝继续（保留全部已有成果与账本）：
              </div>
              <div className="flex flex-wrap items-center gap-3">
                <label className="inline-flex items-center gap-1.5" style={{ color: 'var(--text-secondary)' }}>
                  <span>新剩余调用轮次</span>
                  <input
                    type="number"
                    min={1}
                    value={extraTurns}
                    onChange={(e) => setExtraTurns(e.target.value)}
                    className="w-20 rounded-lg border px-2 py-1 text-[12px] outline-none"
                    style={{ backgroundColor: 'var(--bg-app)', borderColor: 'var(--border-subtle)', color: 'var(--text-primary)' }}
                  />
                </label>
                <label className="inline-flex items-center gap-1.5" style={{ color: 'var(--text-secondary)' }}>
                  <span>新剩余 Tokens</span>
                  <input
                    type="number"
                    min={10000}
                    step={50000}
                    value={extraTokens}
                    onChange={(e) => setExtraTokens(e.target.value)}
                    className="w-28 rounded-lg border px-2 py-1 text-[12px] outline-none"
                    style={{ backgroundColor: 'var(--bg-app)', borderColor: 'var(--border-subtle)', color: 'var(--text-primary)' }}
                  />
                </label>
                <button
                  type="button"
                  onClick={handleAuthorizeBudget}
                  disabled={busy !== null}
                  className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[12px] font-medium text-white cursor-pointer disabled:opacity-50"
                  style={{ backgroundColor: 'var(--accent)' }}
                >
                  {busy === 'authorize' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                  <span>追加额度并继续</span>
                </button>
              </div>
            </div>
          )}

          {/* Collapsible Tool Activity Timeline (OpenResearch / DeepSeek style) */}
          {snapshot.activity_total > 0 && (
            <div
              className="rounded-2xl border"
              style={{
                backgroundColor: 'var(--bg-surface)',
                borderColor: 'var(--border-subtle)',
              }}
            >
              <button
                onClick={() => setToolsExpanded((v) => !v)}
                className="flex w-full items-center justify-between px-4 py-3 text-left text-[13px] cursor-pointer"
              >
                <div className="flex items-center gap-2">
                  <Wrench className="h-4 w-4" style={{ color: 'var(--text-muted)' }} />
                  <span className="font-medium">
                    已执行 {snapshot.activity_total} 项工具操作
                    {snapshot.activity.length < snapshot.activity_total
                      ? `（展示最近 ${snapshot.activity.length} 项）`
                      : ''}
                  </span>
                </div>
                {toolsExpanded ? (
                  <ChevronDown className="h-4 w-4" style={{ color: 'var(--text-muted)' }} />
                ) : (
                  <ChevronRight className="h-4 w-4" style={{ color: 'var(--text-muted)' }} />
                )}
              </button>

              {toolsExpanded && (
                <div className="border-t divide-y" style={{ borderColor: 'var(--border-subtle)' }}>
                  {snapshot.activity.map((act, i) => {
                    const isOpen = expandedToolIdx === i;
                    const ok = act.status === 'ok' || act.status === 'completed';
                    return (
                      <div key={i} className="px-4 py-2.5 text-[12.5px]" style={{ borderColor: 'var(--border-subtle)' }}>
                        <button
                          onClick={() => setExpandedToolIdx(isOpen ? null : i)}
                          className="flex w-full items-center justify-between gap-2 text-left cursor-pointer"
                        >
                          <div className="flex items-center gap-2 min-w-0">
                            <span
                              className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                                ok ? 'bg-emerald-500' : act.error ? 'bg-rose-500' : 'bg-amber-400'
                              }`}
                            />
                            <span className="font-mono font-medium">{act.tool || 'action'}</span>
                            {act.summary && (
                              <span className="truncate" style={{ color: 'var(--text-muted)' }}>
                                — {act.summary}
                              </span>
                            )}
                          </div>
                          <span className="shrink-0 font-mono text-[11px]" style={{ color: 'var(--text-muted)' }}>
                            {act.attempt || ''}
                          </span>
                        </button>
                        {act.error && (
                          <div className="mt-1.5 rounded-lg bg-rose-500/10 px-2.5 py-1.5 text-[12px] text-rose-400">
                            {act.error}
                          </div>
                        )}
                        {isOpen && (
                          <pre
                            className="mt-2 max-h-60 overflow-auto rounded-lg p-2.5 text-[11.5px] font-mono"
                            style={{ backgroundColor: 'var(--bg-app)', color: 'var(--text-secondary)' }}
                          >
                            {JSON.stringify(
                              { arguments: act.arguments, observed: act.observed },
                              null,
                              2
                            )}
                          </pre>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}

          {/* Pending Execution Approval Card */}
          {snapshot.approval && (
            <div className="rounded-2xl border border-amber-500/50 bg-amber-500/5 p-4">
              <div className="flex items-center gap-2 text-[14px] font-semibold text-amber-400">
                <ShieldAlert className="h-4.5 w-4.5" />
                <span>等待批准执行命令</span>
              </div>
              {snapshot.approval.execution ? (
                <div className="mt-3 space-y-2 text-[12.5px]">
                  <div
                    className="rounded-xl border p-3 font-mono text-[12px] overflow-x-auto"
                    style={{ backgroundColor: 'var(--bg-app)', borderColor: 'var(--border-subtle)' }}
                  >
                    <div className="flex items-center gap-1.5 mb-1 text-[11px]" style={{ color: 'var(--text-muted)' }}>
                      <Terminal className="h-3 w-3" />
                      <span>cwd: {snapshot.approval.execution.cwd}</span>
                      <span>· timeout: {snapshot.approval.execution.timeout_sec}s</span>
                    </div>
                    <div className="select-all">{snapshot.approval.execution.argv.join(' ')}</div>
                  </div>
                </div>
              ) : (
                <pre
                  className="mt-2.5 overflow-x-auto rounded-xl p-3 text-[12px] font-mono"
                  style={{ backgroundColor: 'var(--bg-app)' }}
                >
                  {snapshot.approval.call?.function?.name}: {snapshot.approval.call?.function?.arguments}
                </pre>
              )}

              <div className="mt-3.5 flex flex-wrap items-center justify-between gap-3">
                <label className="inline-flex items-center gap-2 text-[12.5px] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={rememberExec}
                    onChange={(e) => setRememberExec(e.target.checked)}
                    className="rounded"
                  />
                  <span style={{ color: 'var(--text-secondary)' }}>本会话后续相同范围免重复确认</span>
                </label>

                <div className="flex items-center gap-2">
                  <button
                    onClick={() => setShowRejectBox((v) => !v)}
                    disabled={busy !== null}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 px-3 py-1.5 text-[12.5px] font-medium text-rose-400 cursor-pointer"
                  >
                    <XCircle className="h-3.5 w-3.5" />
                    <span>拒绝</span>
                  </button>
                  <button
                    onClick={handleApprove}
                    disabled={busy !== null}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-1.5 text-[12.5px] font-medium text-white hover:bg-emerald-500 cursor-pointer"
                  >
                    {busy === 'approve' ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <CheckCircle2 className="h-3.5 w-3.5" />
                    )}
                    <span>批准执行</span>
                  </button>
                </div>
              </div>

              {showRejectBox && (
                <div className="mt-3 flex items-center gap-2">
                  <input
                    value={rejectReason}
                    onChange={(e) => setRejectReason(e.target.value)}
                    placeholder="填写拒绝原因（会反馈给模型调整方案）..."
                    className="flex-1 rounded-lg border px-3 py-1.5 text-[12.5px] outline-none"
                    style={{ backgroundColor: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
                  />
                  <button
                    onClick={handleReject}
                    disabled={busy === 'reject'}
                    className="rounded-lg bg-rose-600 px-3 py-1.5 text-[12.5px] font-medium text-white cursor-pointer"
                  >
                    提交拒绝
                  </button>
                </div>
              )}
            </div>
          )}

          {/* Delivery Summary Card */}
          {delivery && (delivery.summary || delivery.files.length > 0) && (
            <div
              className="rounded-2xl border p-5"
              style={{
                backgroundColor: 'var(--bg-surface)',
                borderColor: delivery.current ? 'var(--border-strong)' : 'var(--border-subtle)',
              }}
            >
              <div className="mb-3 flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <CheckCircle2
                    className={`h-4.5 w-4.5 ${delivery.current ? 'text-emerald-500' : 'text-amber-400'}`}
                  />
                  <span className="text-[14px] font-semibold">
                    {delivery.current ? '正式交付摘要' : '历史交付记录'}
                  </span>
                </div>
                <span className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
                  {delivery.files.length} 项可预览成果
                </span>
              </div>

              {delivery.verification_badges && delivery.verification_badges.length > 0 && (
                <div className="mb-3 flex flex-wrap gap-1.5">
                  {delivery.verification_badges.map((badge, bi) => {
                    const toneCls =
                      badge.tone === 'emerald'
                        ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-400'
                        : badge.tone === 'sky'
                          ? 'border-sky-500/35 bg-sky-500/10 text-sky-400'
                          : badge.tone === 'amber'
                            ? 'border-amber-500/35 bg-amber-500/10 text-amber-400'
                            : 'border-zinc-700 bg-zinc-800/70 text-zinc-300';
                    return (
                      <span
                        key={`${badge.kind}-${bi}`}
                        title={badge.detail || badge.label}
                        className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${toneCls}`}
                      >
                        {badge.label}
                      </span>
                    );
                  })}
                </div>
              )}

              {delivery.summary && <MarkdownView content={delivery.summary} />}

              {delivery.unresolved.length > 0 && (
                <div className="mt-3 rounded-xl border border-amber-500/30 bg-amber-500/5 p-3 text-[12.5px]">
                  <div className="mb-1 font-medium text-amber-400">未决项</div>
                  <ul className="list-disc pl-4 space-y-0.5" style={{ color: 'var(--text-secondary)' }}>
                    {delivery.unresolved.map((u, i) => (
                      <li key={i}>{u}</li>
                    ))}
                  </ul>
                </div>
              )}

              {delivery.files.length > 0 && (
                <div className="mt-4 flex flex-wrap gap-2">
                  {delivery.files.slice(0, 8).map((f) => (
                    <button
                      key={`${f.mount}/${f.path}`}
                      onClick={() => onSelectArtifact(f)}
                      onContextMenu={(e) => {
                        e.preventDefault();
                        setFileCtxMenu({
                          x: e.clientX,
                          y: e.clientY,
                          target: { mount: f.mount, path: f.path, name: f.name },
                        });
                      }}
                      title={`${f.path}（左键预览 · 右键打开文件夹/复制路径）`}
                      className="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-[12px] transition-colors cursor-pointer"
                      style={{
                        backgroundColor: 'var(--bg-app)',
                        borderColor: 'var(--border-subtle)',
                        color: 'var(--text-primary)',
                      }}
                    >
                      <FileText className="h-3.5 w-3.5" style={{ color: 'var(--accent)' }} />
                      <span className="max-w-[200px] truncate">{f.name}</span>
                    </button>
                  ))}
                  {delivery.files.length > 8 && (
                    <button
                      onClick={onToggleDrawer}
                      className="rounded-lg px-2.5 py-1.5 text-[12px] cursor-pointer"
                      style={{ color: 'var(--accent)' }}
                    >
                      查看全部 {delivery.files.length} 项 →
                    </button>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Queued (Pending Adoption) Feedback Bubbles */}
          {(snapshot.feedback_submissions || [])
            .filter((s) => s.status !== 'applied' && s.feedback)
            .map((sub, si) => (
              <div key={sub.submission_id || `pending-fb-${si}`} className="flex justify-end">
                <div
                  className="max-w-[82%] rounded-2xl border px-4 py-3 text-[13.5px] leading-relaxed"
                  style={{
                    backgroundColor: 'var(--bg-surface)',
                    borderColor: 'rgba(245, 158, 11, 0.45)',
                  }}
                >
                  <div className="mb-1 flex items-center gap-2 text-[11px] font-medium text-amber-400">
                    <span className="inline-block h-1.5 w-1.5 rounded-full bg-amber-400 animate-pulse" />
                    <span>
                      {snapshot.worker_live
                        ? '已排队 · 等待当前步骤完成后立即采纳'
                        : '待采纳意见 · 点击「继续」后生效'}
                    </span>
                  </div>
                  <div className="whitespace-pre-wrap">{sub.feedback}</div>
                </div>
              </div>
            ))}

          {/* Interrupted Process Recovery Card */}
          {hasInterruptedProcess && (
            <div className="rounded-2xl border border-amber-500/40 bg-amber-500/10 p-4 text-[13px]">
              <div className="flex items-start gap-2.5">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
                <div className="min-w-0 flex-1 space-y-2">
                  <div className="font-medium text-amber-300">
                    检测到上次关闭客户端时有一条命令被异常中断（无法自动重放）
                  </div>
                  <div className="text-[12.5px] leading-relaxed" style={{ color: 'var(--text-secondary)' }}>
                    出于安全与账本审计约束，系统不会在未知状态下自动重跑已发出的进程。确认该命令已停止后，可将其标记为「已中断（不重放）」并立即恢复当前会话。
                  </div>
                  <div className="pt-1">
                    <button
                      type="button"
                      onClick={() => void handleReconcileInterrupted()}
                      disabled={busy === 'reconcile'}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-amber-500 px-3.5 py-1.5 text-[12.5px] font-medium text-zinc-950 hover:bg-amber-400 disabled:opacity-50 cursor-pointer"
                    >
                      {busy === 'reconcile' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                      <span>确认命令已中断并继续任务</span>
                    </button>
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* Running Indicator */}
          {snapshot.worker_live && (
            <div
              className="flex items-center justify-between rounded-xl border px-4 py-2.5 text-[13px]"
              style={{
                backgroundColor: 'var(--bg-surface)',
                borderColor: snapshot.stop_requested ? 'rgba(245, 158, 11, 0.45)' : 'var(--border-subtle)',
                color: 'var(--text-secondary)',
              }}
            >
              <div className="min-w-0 flex-1 pr-3">
                <div className="flex items-center gap-2">
                  <Loader2 className="h-4 w-4 shrink-0 animate-spin" style={{ color: snapshot.stop_requested ? '#f59e0b' : 'var(--accent)' }} />
                  <span>
                    {snapshot.stop_requested
                      ? '已请求安全暂停：正在等待当前模型/命令返回后落盘暂停（不丢进度）…'
                      : '研究任务正在推进中，界面将自动刷新最新回执与成果…'}
                  </span>
                </div>
                {snapshot.live_progress?.message && (
                  <div
                    className="mt-1 truncate pl-6 font-mono text-[12px] opacity-85"
                    title={snapshot.live_progress.message}
                  >
                    {snapshot.live_progress.message}
                  </div>
                )}
              </div>
            </div>
          )}

          {(snapshot.execution_host || (snapshot.live_progress?.lines?.length ?? 0) > 0) && (
            <RemoteHostPanel
              hostId={snapshot.execution_host || null}
              workerLive={snapshot.worker_live}
              lines={snapshot.live_progress?.lines || []}
            />
          )}
        </div>
      </div>

      {/* Bottom Sticky Feedback Composer */}
      <div className="shrink-0 border-t px-5 py-3" style={{ borderColor: 'var(--border-subtle)' }}>
        <div
          className="mx-auto max-w-[780px] rounded-2xl border"
          style={{
            backgroundColor: 'var(--bg-surface)',
            borderColor: 'var(--border-strong)',
          }}
        >
          <textarea
            value={feedback}
            onChange={(e) => setFeedback(e.target.value)}
            onKeyDown={(e) => {
              if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                e.preventDefault();
                void handleSendFeedback();
              }
            }}
            rows={2}
            placeholder="补充修改意见、追问或下一步指令…（Ctrl + Enter 发送，只重做受影响部分）"
            className="w-full resize-none bg-transparent px-4 pt-3 pb-1 text-[13.5px] outline-none placeholder:opacity-55"
          />
          <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 pb-2.5 pt-1">
            <div className="flex items-center gap-1.5">
              <CapabilitiesPopover
                snapshot={snapshot}
                requireReview={requireReview}
                visionAvailable={Boolean(meta?.vision_route?.available)}
                busy={busy}
                onGrantAccess={handleGrantAccess}
                onToggleAutoApprove={handleToggleAutoApprove}
                onToggleRequireReview={() => setRequireReview((v) => !v)}
              />
            </div>
            <div className="flex items-center gap-2">
              <BudgetRingPopover
                summary={resSummary}
                workerLive={snapshot.worker_live}
                taskStatus={snapshot.manifest.status}
                busy={busy === 'authorize'}
                onAuthorize={handleAuthorizeDirect}
              />

              {meta && meta.profiles.length > 0 && (
                <div
                  className="inline-flex items-center gap-1.5 rounded-lg border px-2 py-1"
                  style={{ borderColor: 'var(--border-subtle)', backgroundColor: 'var(--bg-app)' }}
                  title="切换当前会话模型（保留原账本）"
                >
                  <Cpu className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--text-muted)' }} />
                  <select
                    value={snapshot.model || ''}
                    disabled={busy === 'switch' || snapshot.worker_live}
                    onChange={(e) => void handleSwitchModel(e.target.value)}
                    className="max-w-[180px] bg-transparent text-[12px] font-mono outline-none cursor-pointer disabled:opacity-50"
                    style={{ color: 'var(--text-primary)' }}
                  >
                    {snapshot.model && !meta.profiles.some((p) => p.selector === snapshot.model) && (
                      <option
                        value={snapshot.model}
                        style={{ backgroundColor: 'var(--bg-surface)', color: 'var(--text-primary)' }}
                      >
                        {snapshot.model}
                      </option>
                    )}
                    {meta.profiles.map((p) => (
                      <option
                        key={p.selector}
                        value={p.selector}
                        style={{ backgroundColor: 'var(--bg-surface)', color: 'var(--text-primary)' }}
                      >
                        {p.model} ({p.selector.replace('profile:', '')})
                      </option>
                    ))}
                  </select>
                </div>
              )}

              {snapshot.worker_live && (
                <button
                  onClick={handlePause}
                  disabled={busy === 'stop' || snapshot.stop_requested}
                  title="在安全边界暂停当前任务（等待当前步骤落盘后停止）"
                  className="inline-flex items-center gap-1.5 rounded-xl border border-rose-500/40 bg-rose-500/12 px-3 py-1.5 text-[12.5px] font-medium text-rose-400 hover:bg-rose-500/20 disabled:opacity-50 cursor-pointer"
                >
                  <Square className="h-3 w-3 fill-current" />
                  <span>{snapshot.stop_requested ? '暂停中…' : '安全暂停'}</span>
                </button>
              )}
              <button
                onClick={handleSendFeedback}
                disabled={busy === 'feedback' || !feedback.trim()}
                title={snapshot.worker_live ? '将意见加入排队，当前步骤完成后立即采纳' : '发送意见并继续任务'}
                className="inline-flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-[12.5px] font-medium disabled:opacity-35 cursor-pointer"
                style={{ backgroundColor: 'var(--btn-primary-bg)', color: 'var(--btn-primary-fg)' }}
              >
                {busy === 'feedback' ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <ArrowUp className="h-3.5 w-3.5" />
                )}
                <span>{snapshot.worker_live ? '排队发送' : '发送并继续'}</span>
              </button>
            </div>
          </div>
        </div>
      </div>

      <FileContextMenu
        task={snapshot.task}
        state={fileCtxMenu}
        onClose={() => setFileCtxMenu(null)}
        onPreview={(target) =>
          onSelectArtifact({ group: target.mount, mount: target.mount, path: target.path, name: target.name })
        }
        onNotify={onNotify}
      />
    </div>
  );
}
