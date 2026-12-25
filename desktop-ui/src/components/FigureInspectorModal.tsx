import { useEffect, useRef, useState } from 'react';
import { Code2, Image as ImageIcon, Loader2, PenTool, Plus, Send, Trash2, X } from 'lucide-react';
import { api } from '../api';
import type { FigureAnnotationItem, FigureBundle } from '../types';

interface FigureInspectorModalProps {
  task: string;
  figurePath: string;
  currentImageUrl: string;
  onClose: () => void;
  onSubmitted?: (message: string) => void;
}

interface DraftBox {
  startX: number;
  startY: number;
  endX: number;
  endY: number;
}

export function FigureInspectorModal({
  task,
  figurePath,
  currentImageUrl,
  onClose,
  onSubmitted,
}: FigureInspectorModalProps) {
  const [bundle, setBundle] = useState<FigureBundle | null>(null);
  const [mode, setMode] = useState<'figure' | 'code'>('figure');
  const [selectedVersion, setSelectedVersion] = useState<'current' | number>('current');
  const [displayUrl, setDisplayUrl] = useState<string>(currentImageUrl);
  const [codeText, setCodeText] = useState<string>('');
  const [codeLoading, setCodeLoading] = useState(false);

  const [items, setItems] = useState<FigureAnnotationItem[]>([]);
  const [draftBox, setDraftBox] = useState<DraftBox | null>(null);
  const [pendingRegion, setPendingRegion] = useState<{ x: number; y: number; w: number; h: number } | null>(null);
  const [noteInput, setNoteInput] = useState('');
  const [quickNote, setQuickNote] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const stageRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api.getFigures(task)
      .then((list) => {
        const clean = figurePath.replace(/^workspace\//, '');
        const found = list.find((b) => b.path === clean || b.path === figurePath);
        if (found) setBundle(found);
      })
      .catch(() => {});
  }, [task, figurePath]);

  useEffect(() => {
    if (selectedVersion === 'current') {
      setDisplayUrl(currentImageUrl);
      return;
    }
    let revoked = false;
    let objUrl: string | null = null;
    api.fetchFigureRevisionBlob(task, figurePath, selectedVersion)
      .then(({ blob }) => {
        if (revoked) return;
        objUrl = URL.createObjectURL(blob);
        setDisplayUrl(objUrl);
      })
      .catch(() => setDisplayUrl(currentImageUrl));
    return () => {
      revoked = true;
      if (objUrl) URL.revokeObjectURL(objUrl);
    };
  }, [task, figurePath, selectedVersion, currentImageUrl]);

  useEffect(() => {
    if (mode !== 'code' || !bundle?.generator_script) return;
    setCodeLoading(true);
    api.fetchFileBlob(task, 'workspace', bundle.generator_script)
      .then(({ blob }) => blob.text())
      .then((txt) => setCodeText(txt))
      .catch(() => setCodeText('# 无法读取关联绘图脚本'))
      .finally(() => setCodeLoading(false));
  }, [mode, task, bundle?.generator_script]);

  const toNormalized = (e: React.MouseEvent) => {
    const rect = stageRef.current?.getBoundingClientRect();
    if (!rect || rect.width === 0 || rect.height === 0) return { x: 0, y: 0 };
    return {
      x: Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width)),
      y: Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height)),
    };
  };

  const handleMouseDown = (e: React.MouseEvent) => {
    if (mode !== 'figure' || selectedVersion !== 'current' || pendingRegion) return;
    const pt = toNormalized(e);
    setDraftBox({ startX: pt.x, startY: pt.y, endX: pt.x, endY: pt.y });
  };

  const handleMouseMove = (e: React.MouseEvent) => {
    if (!draftBox) return;
    const pt = toNormalized(e);
    setDraftBox((prev) => (prev ? { ...prev, endX: pt.x, endY: pt.y } : null));
  };

  const handleMouseUp = () => {
    if (!draftBox) return;
    const x = Math.min(draftBox.startX, draftBox.endX);
    const y = Math.min(draftBox.startY, draftBox.endY);
    const w = Math.abs(draftBox.endX - draftBox.startX);
    const h = Math.abs(draftBox.endY - draftBox.startY);
    setDraftBox(null);
    if (w >= 0.025 && h >= 0.025) {
      setPendingRegion({ x, y, w, h });
      setNoteInput('');
    }
  };

  const commitPendingRegion = () => {
    const note = noteInput.trim();
    if (!note || !pendingRegion) return;
    setItems((prev) => [
      ...prev,
      { id: `${Date.now()}-${prev.length}`, note, ...pendingRegion },
    ]);
    setPendingRegion(null);
    setNoteInput('');
  };

  const addQuickItem = () => {
    const note = quickNote.trim();
    if (!note) return;
    setItems((prev) => [...prev, { id: `${Date.now()}-${prev.length}`, note }]);
    setQuickNote('');
  };

  const handleSubmitRevisions = async () => {
    if (!items.length) return;
    try {
      setSubmitting(true);
      setErrorMsg(null);
      const res = await api.reviseFigure(task, figurePath, items, bundle?.generator_script);
      onSubmitted?.(res.message || '已提交图表修订请求');
      onClose();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '提交修订失败');
    } finally {
      setSubmitting(false);
    }
  };

  const liveRect = draftBox
    ? {
        x: Math.min(draftBox.startX, draftBox.endX),
        y: Math.min(draftBox.startY, draftBox.endY),
        w: Math.abs(draftBox.endX - draftBox.startX),
        h: Math.abs(draftBox.endY - draftBox.startY),
      }
    : null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-xs">
      <div
        className="flex h-[88vh] w-full max-w-[1160px] flex-col overflow-hidden rounded-2xl border shadow-2xl"
        style={{ backgroundColor: 'var(--bg-app)', borderColor: 'var(--border-strong)' }}
      >
        {/* Top Bar */}
        <div
          className="flex items-center justify-between border-b px-4 py-3"
          style={{ borderColor: 'var(--border-subtle)', backgroundColor: 'var(--bg-surface)' }}
        >
          <div className="flex items-center gap-3 min-w-0">
            <PenTool className="h-4 w-4 text-orange-400 shrink-0" />
            <span className="truncate font-mono text-[13px] font-semibold">
              {bundle?.name || figurePath}
            </span>
            {bundle?.generator_script && (
              <span className="hidden sm:inline rounded-md bg-zinc-800 px-2 py-0.5 font-mono text-[11px] text-zinc-400">
                {bundle.generator_script}
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            {/* Version History Switcher */}
            {bundle && bundle.revisions.length > 0 && (
              <div className="flex items-center gap-1 rounded-lg border p-0.5 text-[11.5px]" style={{ borderColor: 'var(--border-subtle)' }}>
                {bundle.revisions.map((rev) => (
                  <button
                    key={rev.version}
                    type="button"
                    onClick={() => {
                      setMode('figure');
                      setSelectedVersion(rev.version);
                    }}
                    className={`rounded-md px-2 py-0.5 font-mono cursor-pointer ${
                      selectedVersion === rev.version ? 'bg-zinc-700 text-white' : 'text-zinc-400 hover:text-zinc-200'
                    }`}
                  >
                    v{rev.version}
                  </button>
                ))}
                <button
                  type="button"
                  onClick={() => setSelectedVersion('current')}
                  className={`rounded-md px-2 py-0.5 font-mono cursor-pointer ${
                    selectedVersion === 'current' ? 'bg-emerald-600/80 text-white' : 'text-zinc-400 hover:text-zinc-200'
                  }`}
                >
                  当前
                </button>
              </div>
            )}

            {/* Figure | Code Toggle */}
            <div className="flex items-center rounded-lg border p-0.5 text-[12px]" style={{ borderColor: 'var(--border-subtle)' }}>
              <button
                type="button"
                onClick={() => setMode('figure')}
                className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 cursor-pointer ${
                  mode === 'figure' ? 'bg-zinc-700 text-white' : 'text-zinc-400 hover:text-zinc-200'
                }`}
              >
                <ImageIcon className="h-3.5 w-3.5" />
                <span>Figure</span>
              </button>
              <button
                type="button"
                disabled={!bundle?.generator_script}
                onClick={() => setMode('code')}
                className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 cursor-pointer disabled:opacity-40 ${
                  mode === 'code' ? 'bg-zinc-700 text-white' : 'text-zinc-400 hover:text-zinc-200'
                }`}
              >
                <Code2 className="h-3.5 w-3.5" />
                <span>Code</span>
              </button>
            </div>

            <button
              type="button"
              onClick={onClose}
              className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-white cursor-pointer"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Main Split Area */}
        <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
          {/* Left Canvas / Code Viewer */}
          <div className="relative flex min-h-0 flex-1 items-center justify-center overflow-auto bg-[#0d0d0f] p-6">
            {mode === 'code' ? (
              <div className="h-full w-full overflow-auto rounded-xl border p-4" style={{ borderColor: 'var(--border-subtle)', backgroundColor: '#111114' }}>
                {codeLoading ? (
                  <div className="flex items-center gap-2 text-[13px] text-zinc-400">
                    <Loader2 className="h-4 w-4 animate-spin" />
                    <span>读取绘图脚本中…</span>
                  </div>
                ) : (
                  <pre className="whitespace-pre font-mono text-[12px] leading-relaxed text-zinc-200">
                    {codeText}
                  </pre>
                )}
              </div>
            ) : (
              <div className="flex flex-col items-center gap-2">
                <div className="text-[11.5px] text-zinc-400">
                  {selectedVersion === 'current'
                    ? '在图上按住鼠标拖拽圈选需要修改的区域，松开后输入修订意见'
                    : `正在查看历史归档版本 v${selectedVersion}（切回「当前」可继续圈选修订）`}
                </div>
                <div
                  ref={stageRef}
                  onMouseDown={handleMouseDown}
                  onMouseMove={handleMouseMove}
                  onMouseUp={handleMouseUp}
                  className={`relative inline-block select-none overflow-hidden rounded-xl border bg-white shadow-lg ${
                    selectedVersion === 'current' ? 'cursor-crosshair' : 'cursor-default'
                  }`}
                  style={{ borderColor: 'var(--border-subtle)' }}
                >
                  <img
                    src={displayUrl}
                    alt={figurePath}
                    draggable={false}
                    className="block max-h-[68vh] max-w-full object-contain"
                  />

                  {/* SVG Annotation Layer */}
                  <svg
                    className="pointer-events-none absolute inset-0 h-full w-full"
                    viewBox="0 0 100 100"
                    preserveAspectRatio="none"
                  >
                    {items.map((it, idx) =>
                      it.x !== undefined && it.y !== undefined && it.w !== undefined && it.h !== undefined ? (
                        <g key={it.id}>
                          <ellipse
                            cx={(it.x + it.w / 2) * 100}
                            cy={(it.y + it.h / 2) * 100}
                            rx={(it.w / 2) * 100}
                            ry={(it.h / 2) * 100}
                            fill="rgba(234, 88, 12, 0.10)"
                            stroke="#ea580c"
                            strokeWidth="0.65"
                          />
                          <text
                            x={it.x * 100 + 0.8}
                            y={Math.max(3, it.y * 100 - 0.8)}
                            fill="#ea580c"
                            fontSize="3.2"
                            fontWeight="700"
                          >
                            #{idx + 1}
                          </text>
                        </g>
                      ) : null
                    )}
                    {pendingRegion && (
                      <ellipse
                        cx={(pendingRegion.x + pendingRegion.w / 2) * 100}
                        cy={(pendingRegion.y + pendingRegion.h / 2) * 100}
                        rx={(pendingRegion.w / 2) * 100}
                        ry={(pendingRegion.h / 2) * 100}
                        fill="rgba(234, 88, 12, 0.14)"
                        stroke="#f97316"
                        strokeWidth="0.7"
                        strokeDasharray="1.5 1"
                      />
                    )}
                    {liveRect && (
                      <ellipse
                        cx={(liveRect.x + liveRect.w / 2) * 100}
                        cy={(liveRect.y + liveRect.h / 2) * 100}
                        rx={(liveRect.w / 2) * 100}
                        ry={(liveRect.h / 2) * 100}
                        fill="rgba(249, 115, 22, 0.12)"
                        stroke="#fb923c"
                        strokeWidth="0.6"
                        strokeDasharray="1.5 1"
                      />
                    )}
                  </svg>

                  {/* Inline Note Popover for newly drawn circle */}
                  {pendingRegion && (
                    <div
                      onMouseDown={(e) => e.stopPropagation()}
                      className="absolute z-20 w-64 rounded-xl border p-2.5 shadow-xl"
                      style={{
                        left: `${Math.min(68, Math.max(4, pendingRegion.x * 100))}%`,
                        top: `${Math.min(72, Math.max(4, (pendingRegion.y + pendingRegion.h) * 100 + 2))}%`,
                        backgroundColor: '#18181b',
                        borderColor: 'var(--border-strong)',
                      }}
                    >
                      <textarea
                        autoFocus
                        rows={2}
                        value={noteInput}
                        onChange={(e) => setNoteInput(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' && !e.shiftKey) {
                            e.preventDefault();
                            commitPendingRegion();
                          }
                        }}
                        placeholder="描述此处要修改什么（如：图例移至右上角避免遮挡曲线）"
                        className="w-full resize-none rounded-lg border bg-zinc-900 px-2 py-1.5 text-[12px] text-zinc-100 outline-none"
                        style={{ borderColor: 'var(--border-subtle)' }}
                      />
                      <div className="mt-2 flex justify-end gap-1.5">
                        <button
                          type="button"
                          onClick={() => setPendingRegion(null)}
                          className="rounded-md px-2 py-1 text-[11.5px] text-zinc-400 hover:text-zinc-200 cursor-pointer"
                        >
                          取消
                        </button>
                        <button
                          type="button"
                          onClick={commitPendingRegion}
                          disabled={!noteInput.trim()}
                          className="rounded-md bg-orange-600 px-2.5 py-1 text-[11.5px] font-medium text-white hover:bg-orange-500 disabled:opacity-40 cursor-pointer"
                        >
                          添加
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Right Sidebar: Revision List */}
          <div
            className="flex w-full shrink-0 flex-col border-t lg:w-80 lg:border-t-0 lg:border-l"
            style={{ borderColor: 'var(--border-subtle)', backgroundColor: 'var(--bg-surface)' }}
          >
            <div className="border-b px-4 py-3" style={{ borderColor: 'var(--border-subtle)' }}>
              <div className="text-[13px] font-semibold">修订清单（Revision List）</div>
              <div className="mt-0.5 text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
                提交时将自动归档当前版本，修改源码并重绘。
              </div>
            </div>

            <div className="flex-1 overflow-y-auto p-3 space-y-2">
              {items.length === 0 ? (
                <div className="rounded-xl border border-dashed p-4 text-center text-[12px]" style={{ borderColor: 'var(--border-subtle)', color: 'var(--text-muted)' }}>
                  在左侧图上拖拽画圈添加标注，或在下方直接输入文字修改项。
                </div>
              ) : (
                items.map((it, idx) => (
                  <div
                    key={it.id}
                    className="flex items-start justify-between gap-2 rounded-xl border p-2.5 text-[12.5px]"
                    style={{ borderColor: 'var(--border-subtle)', backgroundColor: 'var(--bg-app)' }}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        <span className="inline-flex h-4.5 w-4.5 shrink-0 items-center justify-center rounded-full bg-orange-500/20 font-mono text-[10.5px] font-semibold text-orange-400">
                          {idx + 1}
                        </span>
                        <span className="break-words text-zinc-200">{it.note}</span>
                      </div>
                      {it.x !== undefined && (
                        <div className="mt-1 pl-6 font-mono text-[10.5px] text-zinc-500">
                          region ({Math.round(it.x * 100)}%, {Math.round((it.y || 0) * 100)}%)
                        </div>
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={() => setItems((prev) => prev.filter((row) => row.id !== it.id))}
                      className="rounded p-1 text-zinc-500 hover:text-rose-400 cursor-pointer"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))
              )}
            </div>

            {/* Quick text item adder + Submit */}
            <div className="border-t p-3 space-y-2.5" style={{ borderColor: 'var(--border-subtle)' }}>
              <div className="flex items-center gap-1.5">
                <input
                  value={quickNote}
                  onChange={(e) => setQuickNote(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      addQuickItem();
                    }
                  }}
                  placeholder="补充整图修改意见…"
                  className="flex-1 rounded-lg border px-2.5 py-1.5 text-[12px] outline-none"
                  style={{ borderColor: 'var(--border-subtle)', backgroundColor: 'var(--bg-app)' }}
                />
                <button
                  type="button"
                  onClick={addQuickItem}
                  disabled={!quickNote.trim()}
                  className="rounded-lg border p-1.5 text-zinc-300 hover:bg-zinc-800 disabled:opacity-40 cursor-pointer"
                  style={{ borderColor: 'var(--border-subtle)' }}
                >
                  <Plus className="h-4 w-4" />
                </button>
              </div>

              {errorMsg && <div className="text-[11.5px] text-rose-400">{errorMsg}</div>}

              <button
                type="button"
                disabled={items.length === 0 || submitting}
                onClick={handleSubmitRevisions}
                className="flex w-full items-center justify-center gap-1.5 rounded-xl bg-orange-600 px-3 py-2 text-[12.5px] font-medium text-white hover:bg-orange-500 disabled:opacity-40 cursor-pointer"
              >
                {submitting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
                <span>提交 Agent 修改重绘（{items.length} 项）</span>
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
