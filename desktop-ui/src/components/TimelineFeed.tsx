import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { TimelineToolItem, TimelineTurn } from '../types';
import { MarkdownView } from './MarkdownView';

interface TimelineFeedProps {
  turns: TimelineTurn[];
  workerLive?: boolean;
}

type FeedSegment =
  | { kind: 'reply'; key: string; content: string }
  | { kind: 'tools'; key: string; items: TimelineToolItem[] };

function ToolRow({ item }: { item: TimelineToolItem }) {
  const [open, setOpen] = useState(false);
  const ok = item.status === 'ok' || item.status === 'completed';
  const hasDetail = Boolean(item.error || item.summary);

  return (
    <div className="text-[12px]">
      <button
        type="button"
        onClick={() => hasDetail && setOpen((v) => !v)}
        className={`group flex w-full items-center gap-2 py-1 text-left transition-colors ${
          hasDetail ? 'cursor-pointer hover:text-zinc-200' : 'cursor-default'
        }`}
        style={{ color: ok ? 'var(--text-muted)' : '#fb7185' }}
      >
        <span
          className={`h-1.5 w-1.5 shrink-0 rounded-full ${
            ok ? 'bg-emerald-500/70' : 'bg-rose-400'
          }`}
        />
        <span className="truncate">{item.label}</span>
        {item.duration_sec != null && (
          <span className="shrink-0 font-mono text-[11px] opacity-70">{item.duration_sec}s</span>
        )}
        {!ok && item.error && !open && (
          <span className="truncate text-[11px] text-rose-400/80">· {item.error}</span>
        )}
        {hasDetail && (
          <span className="ml-auto shrink-0 opacity-50 group-hover:opacity-100">
            {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
          </span>
        )}
      </button>
      {open && hasDetail && (
        <div
          className="ml-3.5 mt-0.5 mb-1.5 border-l pl-3 text-[11.5px] leading-relaxed"
          style={{ borderColor: 'var(--border-subtle)', color: 'var(--text-secondary)' }}
        >
          {item.summary && <div className="whitespace-pre-wrap">{item.summary}</div>}
          {item.error && <div className="mt-1 font-mono text-rose-400">{item.error}</div>}
        </div>
      )}
    </div>
  );
}

function CollapsibleToolGroup({
  items,
  isLatestActive,
}: {
  items: TimelineToolItem[];
  isLatestActive: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const failedCount = items.filter((it) => it.status !== 'ok' && it.status !== 'completed').length;
  const totalDuration = items.reduce((acc, it) => acc + (it.duration_sec || 0), 0);
  const latest = items[items.length - 1];

  const summaryText =
    items.length === 1
      ? latest.label
      : `已执行 ${items.length} 项操作 · 最新：${latest.label}`;

  return (
    <div className="my-1">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="group inline-flex max-w-full items-center gap-1.5 rounded-lg px-2 py-1 text-[12px] transition-colors hover:bg-zinc-800/60 cursor-pointer"
        style={{ color: failedCount > 0 && items.length === 1 ? '#fb7185' : 'var(--text-muted)' }}
      >
        {expanded ? (
          <ChevronDown className="h-3.5 w-3.5 shrink-0 opacity-70" />
        ) : (
          <ChevronRight className="h-3.5 w-3.5 shrink-0 opacity-70" />
        )}
        <span
          className={`h-1.5 w-1.5 shrink-0 rounded-full ${
            isLatestActive
              ? 'animate-pulse bg-sky-400'
              : failedCount > 0
                ? 'bg-amber-400'
                : 'bg-emerald-500/70'
          }`}
        />
        <span className="truncate">{summaryText}</span>
        {totalDuration >= 0.5 && (
          <span className="shrink-0 font-mono text-[11px] opacity-65">
            {totalDuration.toFixed(1)}s
          </span>
        )}
        {failedCount > 0 && items.length > 1 && (
          <span className="shrink-0 text-[11px] text-rose-400/90">· {failedCount} 项受阻</span>
        )}
      </button>

      {expanded && (
        <div
          className="ml-3 mt-1 mb-2 border-l pl-3 space-y-0.5"
          style={{ borderColor: 'var(--border-subtle)' }}
        >
          {items.map((tool, idx) => (
            <ToolRow key={idx} item={tool} />
          ))}
        </div>
      )}
    </div>
  );
}

export function TimelineFeed({ turns, workerLive = false }: TimelineFeedProps) {
  if (!turns.length) return null;

  // Group consecutive tool actions between prose replies into compact collapsible blocks.
  const segments: FeedSegment[] = [];
  for (const turn of turns) {
    if (turn.reply) {
      segments.push({ kind: 'reply', key: `r-${turn.turn}`, content: turn.reply });
    }
    if (turn.tools.length > 0) {
      const prev = segments[segments.length - 1];
      if (prev && prev.kind === 'tools') {
        prev.items = [...prev.items, ...turn.tools];
      } else {
        segments.push({ kind: 'tools', key: `t-${turn.turn}`, items: [...turn.tools] });
      }
    }
  }

  return (
    <div className="space-y-2.5 px-1">
      {segments.map((seg, idx) =>
        seg.kind === 'reply' ? (
          <div key={seg.key} className="text-[14px] leading-relaxed">
            <MarkdownView content={seg.content} />
          </div>
        ) : (
          <CollapsibleToolGroup
            key={seg.key}
            items={seg.items}
            isLatestActive={workerLive && idx === segments.length - 1}
          />
        )
      )}
    </div>
  );
}
